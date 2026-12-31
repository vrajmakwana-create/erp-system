"""End-to-end scenarios run against the local simulation (mock SAP -> pipeline -> mock FinSight).

Test names that start with a test-plan ID (TST_FUN_001 ...) automate that scenario of the test plan.
"""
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
    pipeline = Pipeline()
    yield pipeline
    await pipeline.close()


async def test_TST_FUN_001_happy_path_gl(pipe: Pipeline):
    await pipe.generate(count=30, bad_ratio=0, special_ratio=0.2, fx_ratio=0.3, seed=1)
    result = await pipe.cycle()
    assert result["status"] == "EXTRACTED"
    batch = await pipe.batch(result["batch_id"])
    assert batch["status"] == "RECONCILED"
    report = batch["report"]
    sap_rows = (await pipe.sap_stats())["rows"]
    assert report["recordsExtractedFromSource"] == report["recordsLoadedToTarget"] == sap_rows
    assert report["sourceChecksumDebit"] == report["targetChecksumDebit"]
    assert report["debitCreditBalanceVariance"] == "INR 0.00"
    token = await pipe.token()
    assert token["committed_token"] == (await pipe.sap_stats())["currentToken"]
    assert token["pending_batch_id"] is None
    lines = await pipe.fs_lines()
    assert len(lines) == result["lines"]
    special = [line for line in lines if line["payload"]["isSpecialPeriod"]]
    assert all(
        line["payload"]["fiscalPeriod"] == 12 and 13 <= line["payload"]["adjustmentPeriod"] <= 16
        for line in special
    )


async def test_TST_FUN_004_company_codes_route_to_their_tenant(pipe: Pipeline):
    await pipe.generate(count=30, seed=2)
    await pipe.cycle()
    for line in await pipe.fs_lines():
        assert line["tenant_id"] == f"TNT-MER-{line['payload']['companyCode']}-SBX"
    tenants = {line["tenant_id"] for line in await pipe.fs_lines()}
    assert tenants == {"TNT-MER-MC01-SBX", "TNT-MER-MC02-SBX", "TNT-MER-MC03-SBX"}


async def test_TST_FIN_004_ten_malformed_in_batch_of_100(pipe: Pipeline):
    generated = await pipe.generate(count=100, bad_count=10, seed=3)
    expected = {doc["documentKey"]: doc["expectedRule"] for doc in generated["documents"] if doc["badKind"]}
    result = await pipe.cycle()
    parked = await pipe.queue(TOPIC_BEQ, "PARKED")
    assert {message["payload"]["documentId"] for message in parked} == set(expected)
    for message in parked:  # each defect was caught by the rule built for it
        rules = {finding["rule"] for finding in message["error_detail"]}
        assert expected[message["payload"]["documentId"]] in rules
    batch = await pipe.batch(result["batch_id"])
    assert batch["status"] == "RECONCILED_WITH_EXCEPTIONS"
    assert len({line["document_id"] for line in await pipe.fs_lines()}) == 90
    assert (await pipe.token())["committed_token"] == batch["to_token"]


async def test_delta_reads_only_new_changes(pipe: Pipeline):
    await pipe.generate(count=10, seed=4)
    first = await pipe.cycle()
    await pipe.generate(count=5, seed=5)
    second = await pipe.cycle()
    assert second["from_token"] == first["to_token"] and second["documents"] == 5
    assert len({line["document_id"] for line in await pipe.fs_lines()}) == 15


async def test_reversal_creates_reversing_document_and_updates_original(pipe: Pipeline):
    await pipe.generate(count=30, seed=6)
    await pipe.cycle()
    generated = await pipe.generate(count=4, reversal_ratio=0.5, seed=7)
    reversals = [doc for doc in generated["documents"] if doc["template"] == "reversal"]
    assert reversals, "seed should produce at least one SA document to reverse"
    result = await pipe.cycle()
    assert (await pipe.batch(result["batch_id"]))["status"] == "RECONCILED"
    lines_by_doc: dict[str, list[dict]] = {}
    for line in await pipe.fs_lines():
        lines_by_doc.setdefault(line["document_id"], []).append(line)
    for reversal in reversals:
        reversing_lines = lines_by_doc[reversal["documentKey"]]
        assert all(
            line["payload"]["isReversal"] and line["payload"]["reversedDocumentId"] == reversal["reverses"]
            for line in reversing_lines
        )
        original_lines = lines_by_doc[reversal["reverses"]]
        assert all(line["payload"]["isReversed"] and line["version"] == 2 for line in original_lines)


async def test_TST_FIN_002_finsight_429_is_retried(pipe: Pipeline):
    await pipe.generate(count=20, seed=8)
    await pipe.fs_fault(mode="429", count=3, retry_after=1)
    result = await pipe.cycle()
    assert (await pipe.batch(result["batch_id"]))["status"] == "RECONCILED"
    assert len(await pipe.fs_lines()) == result["lines"]
    assert any(record.get("error_code") == "ERR-LOAD-001" for record in pipe.log_records())


async def test_TST_FUN_012_500_goes_to_dlq_then_replay(pipe: Pipeline):
    await pipe.generate(count=30, company_codes=["MC01", "MC02"], seed=9)
    await pipe.fs_fault(mode="500", count=3, tenant="TNT-MER-MC01-SBX")
    result = await pipe.cycle()
    dlq = await pipe.queue(TOPIC_DLQ, "PARKED")
    assert dlq and {message["error_code"] for message in dlq} == {"ERR-LOAD-015"}
    assert {message["payload"]["companyCode"] for message in dlq} == {"MC01"}
    assert (await pipe.batch(result["batch_id"]))["status"] == "RECONCILED_WITH_EXCEPTIONS"

    assert await replay_dlq(pipe.runtime.engine) == len(dlq)
    await pipe.cycle()  # extract finds nothing new; loader sends the replayed documents
    batch = await pipe.batch(result["batch_id"])
    assert batch["status"] == "RECONCILED" and batch["report"]["dlqRecordsRoutedThisBatch"] == 0
    assert len(await pipe.fs_lines()) == result["lines"]


async def test_TST_FIN_007_503_opens_circuit_then_recovers(pipe: Pipeline):
    await pipe.generate(count=15, company_codes=["MC03"], seed=10)
    await pipe.fs_fault(mode="503", count=5)
    result = await pipe.cycle()
    assert pipe.runtime.breaker("cb-finsight-TNT-MER-MC03-SBX").state in ("open", "half_open")
    # Nothing lost, nothing loaded: every document still waits in the ready queue.
    assert len(await pipe.queue(TOPIC_READY, "NEW")) == result["documents"]
    assert (await pipe.batch(result["batch_id"]))["status"] == "EXTRACTED"
    await asyncio.sleep(1.0)  # open time is 60 s x TIME_SCALE, doubled on repeated trips (max 0.9 s)
    await pipe.load()
    await pipe.reconcile()
    assert (await pipe.batch(result["batch_id"]))["status"] == "RECONCILED"


async def test_TST_FIN_007_tenant_locked_pauses_only_that_tenant(pipe: Pipeline):
    await pipe.generate(count=30, seed=11)
    (await pipe.admin_fs.post("/admin/tenants/TNT-MER-MC02-SBX/lock")).raise_for_status()
    result = await pipe.cycle()
    loaded = {line["tenant_id"] for line in await pipe.fs_lines()}
    assert "TNT-MER-MC02-SBX" not in loaded and loaded
    waiting = await pipe.queue(TOPIC_READY, "NEW")
    assert waiting and {message["payload"]["companyCode"] for message in waiting} == {"MC02"}
    assert (await pipe.batch(result["batch_id"]))["status"] == "EXTRACTED"
    (await pipe.admin_fs.post("/admin/tenants/TNT-MER-MC02-SBX/unlock")).raise_for_status()
    await asyncio.sleep(1.0)  # wait out the tenant circuit (max open time 900 s x TIME_SCALE)
    await pipe.load()
    await pipe.reconcile()
    assert (await pipe.batch(result["batch_id"]))["status"] == "RECONCILED"


async def test_504_after_commit_is_detected_without_duplicates(pipe: Pipeline):
    await pipe.generate(count=10, company_codes=["MC01"], seed=12)
    await pipe.fs_fault(mode="504-after-commit", count=1)
    result = await pipe.cycle()
    assert (await pipe.batch(result["batch_id"]))["status"] == "RECONCILED"
    assert len(await pipe.fs_lines()) == result["lines"]


async def test_TST_SEC_001_token_expiry_during_run(pipe: Pipeline):
    await pipe.generate(count=5, seed=13)
    await pipe.cycle()
    (await pipe.admin_fs.post("/admin/tokens/expire")).raise_for_status()
    await pipe.generate(count=5, seed=14)
    result = await pipe.cycle()
    assert (await pipe.batch(result["batch_id"]))["status"] == "RECONCILED"
    assert any(record.get("error_code") == "ERR-LOAD-005" for record in pipe.log_records())


async def test_TST_SEC_002_invalid_token_and_unauthorised_access(clean):
    pipe = Pipeline(time_scale=0.05)  # tenant pause of 3 s, long enough to observe
    try:
        await _sec_002(pipe)
    finally:
        await pipe.close()


async def _sec_002(pipe: Pipeline):
    settings = pipe.settings
    batch_path = "/api/v2/tenants/TNT-MER-MC01-SBX/journal-entries:batch"
    credentials = (settings.finsight_client_id, settings.finsight_client_secret)
    async with httpx.AsyncClient(base_url=settings.finsight_base_url) as client:
        response = await client.post(batch_path, json={})
        assert response.status_code == 401 and response.json()["error"]["code"] == "INVALID_TOKEN"
        response = await client.post("/oauth2/token", data={"grant_type": "client_credentials"},
                                     auth=(settings.finsight_client_id, "wrong"))
        assert response.status_code == 401 and response.json()["error"] == "invalid_client"
        read_only = {"grant_type": "client_credentials", "scope": "finsight.batches.read"}
        token = (await client.post("/oauth2/token", data=read_only, auth=credentials)).json()["access_token"]
        response = await client.post(batch_path, json={}, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 403 and response.json()["error"]["code"] == "INSUFFICIENT_SCOPE"
    async with httpx.AsyncClient(base_url=settings.sap_base_url) as client:
        response = await client.get("/sap/opu/odata/sap/ZFI_GL_JOURNALENTRY_ODP_SRV/FactsOfJournalEntryItem")
        assert response.status_code == 401

    # Revoked token: the loader pauses (no auto-retry), the next run re-authenticates.
    await pipe.generate(count=5, seed=15)
    await pipe.cycle()
    (await pipe.admin_fs.post("/admin/tokens/revoke")).raise_for_status()
    await pipe.generate(count=5, seed=16)
    result = await pipe.extract()
    await pipe.transform()
    await pipe.load()
    waiting = await pipe.queue(TOPIC_READY, "NEW")
    # The first tenant hit INVALID_TOKEN and was paused.
    assert waiting and len({message["payload"]["tenantId"] for message in waiting}) == 1
    assert any(record.get("error_code") == "ERR-LOAD-006" for record in pipe.log_records())
    await asyncio.sleep(3.2)  # tenant circuit open time (60 s x TIME_SCALE)
    await pipe.load()
    await pipe.reconcile()
    assert (await pipe.batch(result["batch_id"]))["status"] == "RECONCILED"


async def test_TST_REC_001_inr_1_50_discrepancy_is_a_break(pipe: Pipeline):
    await pipe.generate(count=10, company_codes=["MC01"], seed=17)
    result = await pipe.extract()
    await pipe.transform()
    await pipe.load()
    line = (await pipe.fs_lines())[0]
    tamper = {"tenantId": line["tenant_id"], "lineItemId": line["line_item_id"], "deltaAmount": "1.50"}
    (await pipe.admin_fs.post("/admin/tamper", json=tamper)).raise_for_status()
    await pipe.reconcile()
    batch = await pipe.batch(result["batch_id"])
    assert batch["status"] == "BREAK"
    breaks = batch["report"]["breaks"]
    assert len(breaks) == 1 and breaks[0]["errorCode"] == "ERR-RECON-002"
    assert Decimal(breaks[0]["variance"]) == Decimal("1.50")
    token = await pipe.token()
    assert token["committed_token"] is None and token["pending_batch_id"] is None  # token not advanced
    again = await pipe.cycle()  # repeats the same delta; the tampered value is not overwritten
    assert again["from_token"] is None
    assert (await pipe.batch(again["batch_id"]))["status"] == "BREAK"


async def test_missing_document_break_heals_on_repeat_delta(pipe: Pipeline):
    await pipe.generate(count=10, company_codes=["MC02"], seed=18)
    result = await pipe.extract()
    await pipe.transform()
    await pipe.load()
    document_id = (await pipe.fs_lines())[0]["document_id"]
    delete = {"tenantId": "TNT-MER-MC02-SBX", "documentId": document_id}
    (await pipe.admin_fs.post("/admin/delete-document", json=delete)).raise_for_status()
    await pipe.reconcile()
    batch = await pipe.batch(result["batch_id"])
    assert batch["status"] == "BREAK" and batch["report"]["breaks"][0]["errorCode"] == "ERR-RECON-001"
    again = await pipe.cycle()
    repeat_batch = await pipe.batch(again["batch_id"])
    assert repeat_batch["status"] == "RECONCILED"
    # Lines that were already loaded came back as UNCHANGED.
    assert repeat_batch["report"]["recordsSkippedIdempotentDuplicates"] > 0


async def test_TST_FIN_001_sap_failure_mid_batch_publishes_nothing(clean):
    pipeline = Pipeline(sap_package_size=5)
    try:
        await pipeline.generate(count=20, seed=19)
        await pipeline.sap_fault(mode="503", count=5, skip=1)  # page 1 succeeds, then 503 x5
        result = await pipeline.extract()
        assert result["status"] == "FAILED" and result["error_code"] == "ERR-EXT-006"
        assert await pipeline.queue("sap.raw.gl.v1") == []
        assert (await pipeline.token())["committed_token"] is None
        await asyncio.sleep(1.0)  # cb-sap-odata open time (doubled on the repeated trip)
        result = await pipeline.cycle()
        assert result["status"] == "EXTRACTED" and result["pages"] > 1
        assert (await pipeline.batch(result["batch_id"]))["status"] == "RECONCILED"
    finally:
        await pipeline.close()


async def test_truncated_package_is_rejected(pipe: Pipeline):
    await pipe.generate(count=5, seed=20)
    await pipe.sap_fault(mode="drop", count=1)
    result = await pipe.extract()
    assert result == {"status": "FAILED", "error_code": "ERR-EXT-010", "pages": 1}


async def test_TST_NFR_007_time_windows(pipe: Pipeline):
    await pipe.generate(count=3, seed=21)
    ist_0200 = datetime(2026, 12, 23, 20, 30, tzinfo=timezone.utc)  # 02:00 IST on 24 Dec
    assert (await pipe.extract(now=ist_0200)) == {"status": "SKIPPED", "reason": "batch_window"}
    sat_2nd_2300 = datetime(2026, 12, 12, 17, 30, tzinfo=timezone.utc)  # Sat 12 Dec 2026 23:00 IST
    assert (await pipe.extract(now=sat_2nd_2300))["reason"] == "sap_maintenance"
    interval_pipe = Pipeline(extract_interval_minutes=30)
    try:
        first = await interval_pipe.extract()
        assert first["status"] == "EXTRACTED"
        await interval_pipe.transform()
        await interval_pipe.load()
        await interval_pipe.reconcile()
        assert (await interval_pipe.extract())["reason"] == "odp_min_interval"
    finally:
        await interval_pipe.close()
    from sim.loader.worker import run_once as load_once
    first_sun_0300 = datetime(2026, 12, 5, 21, 30, tzinfo=timezone.utc)  # Sun 6 Dec 2026 03:00 IST
    assert await load_once(pipe.runtime, pipe.finsight, now=first_sun_0300) == 0


async def test_TST_FIN_009_duplicate_delivery_is_idempotent(pipe: Pipeline):
    await pipe.generate(count=10, seed=22)
    result = await pipe.cycle()
    before = await pipe.fs_lines()
    redeliver = text(
        "INSERT INTO message_queue (topic, msg_key, payload, batch_id, correlation_id) "
        "SELECT topic, msg_key, payload, batch_id, correlation_id FROM message_queue "
        "WHERE topic = :t AND status = 'DONE' AND batch_id = :b"
    )
    async with pipe.runtime.engine.begin() as conn:  # redeliver every ready message twice
        for _ in range(2):
            await conn.execute(redeliver, {"t": TOPIC_READY, "b": result["batch_id"]})
    await pipe.load()
    after = await pipe.fs_lines()
    versions_after = [(line["line_item_id"], line["version"]) for line in after]
    versions_before = [(line["line_item_id"], line["version"]) for line in before]
    assert versions_after == versions_before


async def test_conflicting_payload_for_same_key_is_rejected(pipe: Pipeline):
    await pipe.generate(count=1, company_codes=["MC01"], seed=23)
    await pipe.extract()
    await pipe.transform()
    message = (await pipe.queue(TOPIC_READY, "NEW"))[0]
    records = message["payload"]["records"]
    from sim.loader.worker import to_wire
    settings = pipe.settings
    credentials = (settings.finsight_client_id, settings.finsight_client_secret)
    async with httpx.AsyncClient(base_url=settings.finsight_base_url) as client:
        token_response = await client.post("/oauth2/token", data={"grant_type": "client_credentials"},
                                           auth=credentials)
        headers = {"Authorization": f"Bearer {token_response.json()['access_token']}"}

        async def send(batch_id, batch_records, key):
            body = {
                "batchId": batch_id,
                "sourceSystem": "S4H-MER-DEV",
                "domain": "gl",
                "recordCount": len(batch_records),
                "records": [to_wire(record) for record in batch_records],
            }
            return await client.post("/api/v2/tenants/TNT-MER-MC01-SBX/journal-entries:batch", json=body,
                                     headers={**headers, "Idempotency-Key": key})

        assert (await send("BATCH-GL-202601010000-900", records, "k1")).status_code == 202
        changed = [
            dict(record, journalEntry=dict(record["journalEntry"], segment="OTHER")) for record in records
        ]
        assert (await send("BATCH-GL-202601010000-901", changed, "k2")).status_code == 202
        response = await client.get(
            "/api/v2/tenants/TNT-MER-MC01-SBX/batches/BATCH-GL-202601010000-901/records", headers=headers
        )
        assert {row["outcome"] for row in response.json()["data"]} == {"REJECTED"}
        assert {row["errorCode"] for row in response.json()["data"]} == {"DUPLICATE_ENTRY"}
        replay = await send("BATCH-GL-202601010000-900", records, "k1")
        assert replay.headers.get("Idempotent-Replayed") == "true"


async def test_TST_REC_003_lineage_from_finsight_back_to_sap(pipe: Pipeline):
    await pipe.generate(count=5, seed=24)
    result = await pipe.cycle()
    raw_by_id = {message["id"]: message for message in await pipe.queue("sap.raw.gl.v1")}
    for line in await pipe.fs_lines():
        lineage = line["payload"]["lineage"]
        assert lineage["extractionBatchId"] == result["batch_id"] == line["extraction_batch_id"]
        # kafkaOffset is "topic:partition:message id".
        message = raw_by_id[int(lineage["kafkaOffset"].split(":")[-1])]
        sap_line = next(item for item in message["payload"]["lines"] if item["BUZEI"] == lineage["lineItem"])
        assert sap_line["BELNR"] == lineage["sapDocumentNumber"]
        assert Decimal(sap_line["HSL"]) == line["amount_lc"]


async def test_logs_have_the_12_mandatory_fields(pipe: Pipeline):
    import re
    await pipe.generate(count=5, bad_count=1, seed=25)
    await pipe.cycle()
    required = ["timestamp", "level", "service", "environment", "correlation_id", "batch_id", "domain",
                "company_code", "event", "message", "record_count", "duration_ms"]
    records = pipe.log_records()
    assert records
    for record in records:
        assert all(field in record for field in required)
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", record["timestamp"])
        assert re.fullmatch(r"[a-z]+(\.[a-z_]+){1,3}", record["event"])
        assert record["batch_id"] is None or re.fullmatch(r"BATCH-[A-Z]+-\d{12}-\d{3}", record["batch_id"])
