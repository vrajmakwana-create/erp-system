"""End-to-end scenarios of D7 run against the local simulation (mock SAP -> pipeline -> mock FinSight).
Each test name carries the D7 test ID it automates."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import text

from sim.common.reference_data import TOPIC_BEQ, TOPIC_DLQ, TOPIC_READY
from sim.cli import replay_dlq
from tests.sim.pipeline import Pipeline

pytestmark = pytest.mark.usefixtures("clean")


@pytest.fixture
async def pipe():
    p = Pipeline()
    yield p
    await p.close()


async def test_TST_FUN_001_happy_path_gl(pipe: Pipeline):
    await pipe.generate(count=30, bad_ratio=0, special_ratio=0.2, fx_ratio=0.3, seed=1)
    res = await pipe.cycle()
    assert res["status"] == "EXTRACTED"
    b = await pipe.batch(res["batch_id"])
    assert b["status"] == "RECONCILED"
    report = b["report"]
    assert report["recordsExtractedFromSource"] == report["recordsLoadedToTarget"] == (await pipe.sap_stats())["rows"]
    assert report["sourceChecksumDebit"] == report["targetChecksumDebit"]
    assert report["debitCreditBalanceVariance"] == "INR 0.00"
    tok = await pipe.token()
    assert tok["committed_token"] == (await pipe.sap_stats())["currentToken"] and tok["pending_batch_id"] is None
    lines = await pipe.fs_lines()
    assert len(lines) == res["lines"]
    special = [ln for ln in lines if ln["payload"]["isSpecialPeriod"]]
    assert all(ln["payload"]["fiscalPeriod"] == 12 and 13 <= ln["payload"]["adjustmentPeriod"] <= 16 for ln in special)


async def test_TST_FUN_004_company_codes_route_to_their_tenant(pipe: Pipeline):
    await pipe.generate(count=30, seed=2)
    await pipe.cycle()
    for ln in await pipe.fs_lines():
        assert ln["tenant_id"] == f"TNT-MER-{ln['payload']['companyCode']}-SBX"
    assert {ln["tenant_id"] for ln in await pipe.fs_lines()} == {"TNT-MER-MC01-SBX", "TNT-MER-MC02-SBX", "TNT-MER-MC03-SBX"}


async def test_TST_FIN_004_ten_malformed_in_batch_of_100(pipe: Pipeline):
    gen = await pipe.generate(count=100, bad_count=10, seed=3)
    expected = {d["documentKey"]: d["expectedRule"] for d in gen["documents"] if d["badKind"]}
    res = await pipe.cycle()
    parked = await pipe.queue(TOPIC_BEQ, "PARKED")
    assert {m["payload"]["documentId"] for m in parked} == set(expected)
    for m in parked:  # each defect was caught by the rule built for it
        assert expected[m["payload"]["documentId"]] in {f["rule"] for f in m["error_detail"]}
    b = await pipe.batch(res["batch_id"])
    assert b["status"] == "RECONCILED_WITH_EXCEPTIONS"
    assert len({ln["document_id"] for ln in await pipe.fs_lines()}) == 90
    assert (await pipe.token())["committed_token"] == b["to_token"]


async def test_delta_reads_only_new_changes(pipe: Pipeline):
    await pipe.generate(count=10, seed=4)
    first = await pipe.cycle()
    await pipe.generate(count=5, seed=5)
    second = await pipe.cycle()
    assert second["from_token"] == first["to_token"] and second["documents"] == 5
    assert len({ln["document_id"] for ln in await pipe.fs_lines()}) == 15


async def test_reversal_creates_reversing_document_and_updates_original(pipe: Pipeline):
    await pipe.generate(count=30, seed=6)
    await pipe.cycle()
    gen = await pipe.generate(count=4, reversal_ratio=0.5, seed=7)
    reversals = [d for d in gen["documents"] if d["template"] == "reversal"]
    assert reversals, "seed should produce at least one SA document to reverse"
    res = await pipe.cycle()
    assert (await pipe.batch(res["batch_id"]))["status"] == "RECONCILED"
    by_doc: dict[str, list[dict]] = {}
    for ln in await pipe.fs_lines():
        by_doc.setdefault(ln["document_id"], []).append(ln)
    for r in reversals:
        rev = by_doc[r["documentKey"]]
        assert all(ln["payload"]["isReversal"] and ln["payload"]["reversedDocumentId"] == r["reverses"] for ln in rev)
        orig = by_doc[r["reverses"]]
        assert all(ln["payload"]["isReversed"] and ln["version"] == 2 for ln in orig)


async def test_TST_FIN_002_finsight_429_is_retried(pipe: Pipeline):
    await pipe.generate(count=20, seed=8)
    await pipe.fs_fault(mode="429", count=3, retry_after=1)
    res = await pipe.cycle()
    assert (await pipe.batch(res["batch_id"]))["status"] == "RECONCILED"
    assert len(await pipe.fs_lines()) == res["lines"]
    assert any(r.get("error_code") == "ERR-LOAD-001" for r in pipe.log_records())


async def test_TST_FUN_012_500_goes_to_dlq_then_replay(pipe: Pipeline):
    await pipe.generate(count=30, company_codes=["MC01", "MC02"], seed=9)
    await pipe.fs_fault(mode="500", count=3, tenant="TNT-MER-MC01-SBX")
    res = await pipe.cycle()
    dlq = await pipe.queue(TOPIC_DLQ, "PARKED")
    assert dlq and {m["error_code"] for m in dlq} == {"ERR-LOAD-015"}
    assert {m["payload"]["companyCode"] for m in dlq} == {"MC01"}
    assert (await pipe.batch(res["batch_id"]))["status"] == "RECONCILED_WITH_EXCEPTIONS"

    assert await replay_dlq(pipe.rt.engine) == len(dlq)
    await pipe.cycle()  # extract finds nothing new; loader sends the replayed documents
    b = await pipe.batch(res["batch_id"])
    assert b["status"] == "RECONCILED" and b["report"]["dlqRecordsRoutedThisBatch"] == 0
    assert len(await pipe.fs_lines()) == res["lines"]


async def test_TST_FIN_007_503_opens_circuit_then_recovers(pipe: Pipeline):
    await pipe.generate(count=15, company_codes=["MC03"], seed=10)
    await pipe.fs_fault(mode="503", count=5)
    res = await pipe.cycle()
    assert pipe.rt.breaker("cb-finsight-TNT-MER-MC03-SBX").state in ("open", "half_open")
    assert len(await pipe.queue(TOPIC_READY, "NEW")) == res["documents"]  # nothing lost, nothing loaded
    assert (await pipe.batch(res["batch_id"]))["status"] == "EXTRACTED"
    await asyncio.sleep(1.0)  # open time is 60 s x TIME_SCALE, doubled on repeated trips (max 0.9 s)
    await pipe.load()
    await pipe.reconcile()
    assert (await pipe.batch(res["batch_id"]))["status"] == "RECONCILED"


async def test_TST_FIN_007_tenant_locked_pauses_only_that_tenant(pipe: Pipeline):
    await pipe.generate(count=30, seed=11)
    (await pipe.admin_fs.post("/admin/tenants/TNT-MER-MC02-SBX/lock")).raise_for_status()
    res = await pipe.cycle()
    loaded = {ln["tenant_id"] for ln in await pipe.fs_lines()}
    assert "TNT-MER-MC02-SBX" not in loaded and loaded
    waiting = await pipe.queue(TOPIC_READY, "NEW")
    assert waiting and {m["payload"]["companyCode"] for m in waiting} == {"MC02"}
    assert (await pipe.batch(res["batch_id"]))["status"] == "EXTRACTED"
    (await pipe.admin_fs.post("/admin/tenants/TNT-MER-MC02-SBX/unlock")).raise_for_status()
    await asyncio.sleep(1.0)  # wait out the tenant circuit (max open time 900 s x TIME_SCALE)
    await pipe.load()
    await pipe.reconcile()
    assert (await pipe.batch(res["batch_id"]))["status"] == "RECONCILED"


async def test_504_after_commit_is_detected_without_duplicates(pipe: Pipeline):
    await pipe.generate(count=10, company_codes=["MC01"], seed=12)
    await pipe.fs_fault(mode="504-after-commit", count=1)
    res = await pipe.cycle()
    assert (await pipe.batch(res["batch_id"]))["status"] == "RECONCILED"
    assert len(await pipe.fs_lines()) == res["lines"]


async def test_TST_SEC_001_token_expiry_during_run(pipe: Pipeline):
    await pipe.generate(count=5, seed=13)
    await pipe.cycle()
    (await pipe.admin_fs.post("/admin/tokens/expire")).raise_for_status()
    await pipe.generate(count=5, seed=14)
    res = await pipe.cycle()
    assert (await pipe.batch(res["batch_id"]))["status"] == "RECONCILED"
    assert any(r.get("error_code") == "ERR-LOAD-005" for r in pipe.log_records())


async def test_TST_SEC_002_invalid_token_and_unauthorised_access(clean):
    pipe = Pipeline(time_scale=0.05)  # tenant pause of 3 s, long enough to observe
    try:
        await _sec_002(pipe)
    finally:
        await pipe.close()


async def _sec_002(pipe: Pipeline):
    s = pipe.settings
    async with httpx.AsyncClient(base_url=s.finsight_base_url) as c:
        r = await c.post("/api/v2/tenants/TNT-MER-MC01-SBX/journal-entries:batch", json={})
        assert r.status_code == 401 and r.json()["error"]["code"] == "INVALID_TOKEN"
        r = await c.post("/oauth2/token", data={"grant_type": "client_credentials"}, auth=(s.finsight_client_id, "wrong"))
        assert r.status_code == 401 and r.json()["error"] == "invalid_client"
        tok = (await c.post("/oauth2/token", data={"grant_type": "client_credentials", "scope": "finsight.batches.read"},
                            auth=(s.finsight_client_id, s.finsight_client_secret))).json()["access_token"]
        r = await c.post("/api/v2/tenants/TNT-MER-MC01-SBX/journal-entries:batch", json={},
                         headers={"Authorization": f"Bearer {tok}"})
        assert r.status_code == 403 and r.json()["error"]["code"] == "INSUFFICIENT_SCOPE"
    async with httpx.AsyncClient(base_url=s.sap_base_url) as c:
        r = await c.get("/sap/opu/odata/sap/ZFI_GL_JOURNALENTRY_ODP_SRV/FactsOfJournalEntryItem")
        assert r.status_code == 401

    # revoked token: the loader pauses (no auto-retry), the next run re-authenticates
    await pipe.generate(count=5, seed=15)
    await pipe.cycle()
    (await pipe.admin_fs.post("/admin/tokens/revoke")).raise_for_status()
    await pipe.generate(count=5, seed=16)
    res = await pipe.extract()
    await pipe.transform()
    await pipe.load()
    waiting = await pipe.queue(TOPIC_READY, "NEW")
    assert waiting and len({m["payload"]["tenantId"] for m in waiting}) == 1  # first tenant hit INVALID_TOKEN, paused
    assert any(r.get("error_code") == "ERR-LOAD-006" for r in pipe.log_records())
    await asyncio.sleep(3.2)  # tenant circuit open time (60 s x TIME_SCALE)
    await pipe.load()
    await pipe.reconcile()
    assert (await pipe.batch(res["batch_id"]))["status"] == "RECONCILED"


async def test_TST_REC_001_inr_1_50_discrepancy_is_a_break(pipe: Pipeline):
    await pipe.generate(count=10, company_codes=["MC01"], seed=17)
    res = await pipe.extract()
    await pipe.transform()
    await pipe.load()
    line = (await pipe.fs_lines())[0]
    (await pipe.admin_fs.post("/admin/tamper", json={"tenantId": line["tenant_id"], "lineItemId": line["line_item_id"],
                                                      "deltaAmount": "1.50"})).raise_for_status()
    await pipe.reconcile()
    b = await pipe.batch(res["batch_id"])
    assert b["status"] == "BREAK"
    brk = b["report"]["breaks"]
    assert len(brk) == 1 and brk[0]["errorCode"] == "ERR-RECON-002" and Decimal(brk[0]["variance"]) == Decimal("1.50")
    tok = await pipe.token()
    assert tok["committed_token"] is None and tok["pending_batch_id"] is None  # token not advanced
    again = await pipe.cycle()  # repeats the same delta; the tampered value is not overwritten
    assert again["from_token"] is None
    assert (await pipe.batch(again["batch_id"]))["status"] == "BREAK"


async def test_missing_document_break_heals_on_repeat_delta(pipe: Pipeline):
    await pipe.generate(count=10, company_codes=["MC02"], seed=18)
    res = await pipe.extract()
    await pipe.transform()
    await pipe.load()
    doc = (await pipe.fs_lines())[0]["document_id"]
    (await pipe.admin_fs.post("/admin/delete-document", json={"tenantId": "TNT-MER-MC02-SBX", "documentId": doc})).raise_for_status()
    await pipe.reconcile()
    b = await pipe.batch(res["batch_id"])
    assert b["status"] == "BREAK" and b["report"]["breaks"][0]["errorCode"] == "ERR-RECON-001"
    again = await pipe.cycle()
    b2 = await pipe.batch(again["batch_id"])
    assert b2["status"] == "RECONCILED"
    assert b2["report"]["recordsSkippedIdempotentDuplicates"] > 0  # already-loaded lines came back UNCHANGED


async def test_TST_FIN_001_sap_failure_mid_batch_publishes_nothing(clean):
    p = Pipeline(sap_package_size=5)
    try:
        await p.generate(count=20, seed=19)
        await p.sap_fault(mode="503", count=5, skip=1)  # page 1 succeeds, then 503 x5
        res = await p.extract()
        assert res["status"] == "FAILED" and res["error_code"] == "ERR-EXT-006"
        assert await p.queue("sap.raw.gl.v1") == []
        assert (await p.token())["committed_token"] is None
        await asyncio.sleep(1.0)  # cb-sap-odata open time (doubled on the repeated trip)
        res = await p.cycle()
        assert res["status"] == "EXTRACTED" and res["pages"] > 1
        assert (await p.batch(res["batch_id"]))["status"] == "RECONCILED"
    finally:
        await p.close()


async def test_truncated_package_is_rejected(pipe: Pipeline):
    await pipe.generate(count=5, seed=20)
    await pipe.sap_fault(mode="drop", count=1)
    res = await pipe.extract()
    assert res == {"status": "FAILED", "error_code": "ERR-EXT-010", "pages": 1}


async def test_TST_NFR_007_time_windows(pipe: Pipeline):
    await pipe.generate(count=3, seed=21)
    ist_0200 = datetime(2026, 12, 23, 20, 30, tzinfo=timezone.utc)  # 02:00 IST on 24 Dec
    assert (await pipe.extract(now=ist_0200)) == {"status": "SKIPPED", "reason": "batch_window"}
    sat_2nd_2300 = datetime(2026, 12, 12, 17, 30, tzinfo=timezone.utc)  # Sat 12 Dec 2026 23:00 IST
    assert (await pipe.extract(now=sat_2nd_2300))["reason"] == "sap_maintenance"
    p30 = Pipeline(extract_interval_minutes=30)
    try:
        first = await p30.extract()
        assert first["status"] == "EXTRACTED"
        await p30.transform()
        await p30.load()
        await p30.reconcile()
        assert (await p30.extract())["reason"] == "odp_min_interval"
    finally:
        await p30.close()
    from sim.loader.worker import run_once as load_once
    first_sun_0300 = datetime(2026, 12, 5, 21, 30, tzinfo=timezone.utc)  # Sun 6 Dec 2026 03:00 IST
    assert await load_once(pipe.rt, pipe.fs, now=first_sun_0300) == 0


async def test_TST_FIN_009_duplicate_delivery_is_idempotent(pipe: Pipeline):
    await pipe.generate(count=10, seed=22)
    res = await pipe.cycle()
    before = await pipe.fs_lines()
    async with pipe.rt.engine.begin() as conn:  # redeliver every ready message twice
        for _ in range(2):
            await conn.execute(text(
                "INSERT INTO message_queue (topic, msg_key, payload, batch_id, correlation_id) "
                "SELECT topic, msg_key, payload, batch_id, correlation_id FROM message_queue "
                "WHERE topic = :t AND status = 'DONE' AND batch_id = :b"), {"t": TOPIC_READY, "b": res["batch_id"]})
    await pipe.load()
    after = await pipe.fs_lines()
    assert [(r["line_item_id"], r["version"]) for r in after] == [(r["line_item_id"], r["version"]) for r in before]


async def test_conflicting_payload_for_same_key_is_rejected(pipe: Pipeline):
    await pipe.generate(count=1, company_codes=["MC01"], seed=23)
    await pipe.extract()
    await pipe.transform()
    msg = (await pipe.queue(TOPIC_READY, "NEW"))[0]
    rec = msg["payload"]["records"]
    from sim.loader.worker import to_wire
    s = pipe.settings
    async with httpx.AsyncClient(base_url=s.finsight_base_url) as c:
        tok = (await c.post("/oauth2/token", data={"grant_type": "client_credentials"},
                            auth=(s.finsight_client_id, s.finsight_client_secret))).json()["access_token"]
        h = {"Authorization": f"Bearer {tok}"}

        async def send(batch_id, records, key):
            body = {"batchId": batch_id, "sourceSystem": "S4H-MER-DEV", "domain": "gl", "recordCount": len(records),
                    "records": [to_wire(r) for r in records]}
            return await c.post("/api/v2/tenants/TNT-MER-MC01-SBX/journal-entries:batch", json=body,
                                headers={**h, "Idempotency-Key": key})

        assert (await send("BATCH-GL-202601010000-900", rec, "k1")).status_code == 202
        changed = [dict(r, journalEntry=dict(r["journalEntry"], segment="OTHER")) for r in rec]
        assert (await send("BATCH-GL-202601010000-901", changed, "k2")).status_code == 202
        res = await c.get("/api/v2/tenants/TNT-MER-MC01-SBX/batches/BATCH-GL-202601010000-901/records", headers=h)
        assert {r["outcome"] for r in res.json()["data"]} == {"REJECTED"}
        assert {r["errorCode"] for r in res.json()["data"]} == {"DUPLICATE_ENTRY"}
        replay = await send("BATCH-GL-202601010000-900", rec, "k1")
        assert replay.headers.get("Idempotent-Replayed") == "true"


async def test_TST_REC_003_lineage_from_finsight_back_to_sap(pipe: Pipeline):
    await pipe.generate(count=5, seed=24)
    res = await pipe.cycle()
    raw = {m["id"]: m for m in await pipe.queue("sap.raw.gl.v1")}
    for ln in await pipe.fs_lines():
        lin = ln["payload"]["lineage"]
        assert lin["extractionBatchId"] == res["batch_id"] == ln["extraction_batch_id"]
        msg = raw[int(lin["kafkaOffset"].split(":")[-1])]
        sap_line = next(x for x in msg["payload"]["lines"] if x["BUZEI"] == lin["lineItem"])
        assert sap_line["BELNR"] == lin["sapDocumentNumber"]
        assert Decimal(sap_line["HSL"]) == ln["amount_lc"]


async def test_logs_have_the_12_mandatory_fields(pipe: Pipeline):
    import re
    await pipe.generate(count=5, bad_count=1, seed=25)
    await pipe.cycle()
    required = ["timestamp", "level", "service", "environment", "correlation_id", "batch_id", "domain",
                "company_code", "event", "message", "record_count", "duration_ms"]
    records = pipe.log_records()
    assert records
    for r in records:
        assert all(k in r for k in required)
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", r["timestamp"])
        assert re.fullmatch(r"[a-z]+(\.[a-z_]+){1,3}", r["event"])
        assert r["batch_id"] is None or re.fullmatch(r"BATCH-[A-Z]+-\d{12}-\d{3}", r["batch_id"])
