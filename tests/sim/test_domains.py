"""Tests for the flow of the 11 domains SRC-002..SRC-012 -> DST-002..DST-012 (sim/domains).

Unit tests cover mapping rules from MAP_All_Domains_v1.md; end-to-end tests run mock SAP -> extract ->
transform -> load -> reconcile -> mock FinSight for every domain, including deltas, idempotent resends,
a reconciliation break, a FinSight outage that ends in the DLQ, and the FinSight contract checks.
"""
from __future__ import annotations

import hashlib
import io
import json
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select, text

from sim.common.config import get_settings
from sim.common.db import make_engine
from sim.common.logs import JsonLogger
from sim.common.models import batch_runs, delta_tokens
from sim.common.runtime import Runtime
from sim.common.time_windows import IST, today_ist
from sim.domain_contracts import ENDPOINTS
from sim.domains import extract, load, mapping, reconcile, transform
from sim.domains.pipeline import Clients, cycle, drain
from sim.domains.registry import DOMAINS, find_domain
from sim.mock_sap.source_generators import BUDGET_ELEMENTS, COST_CENTRE_MASTER

# A time outside the SAP batch window and maintenance, so extraction always runs
NOW = datetime.combine(today_ist(), time(10, 0), tzinfo=IST).astimezone(timezone.utc)
CTX = mapping.Context(environment="DEV", as_of=date(2026, 12, 23))


# Unit tests

@pytest.mark.parametrize("days, bucket", [(-1, "NOT_DUE"), (0, "D0_30"), (30, "D0_30"), (31, "D31_60"),
                                          (90, "D61_90"), (180, "D91_180"), (181, "D180_PLUS")])
def test_ageing_buckets_follow_lookup_L02(days, bucket):
    assert mapping.ageing_bucket(days) == bucket


def test_hierarchy_flattening_matches_the_api_example():
    flat = mapping.hierarchy("MCCA/MCCA_MC01/MCCA_PL01/PL01_PROD")
    assert [flat[f"level{i}"] for i in range(1, 8)] == ["MCCA", "MCCA_MC01", "MCCA_PL01"] + ["PL01_PROD"] * 4
    assert flat["depth"] == 4 and flat["isOrphan"] is False
    assert flat["version"] == hashlib.sha256(b"MCCA/MCCA_MC01/MCCA_PL01/PL01_PROD").hexdigest()
    assert mapping.hierarchy("")["level2"] == "UNASSIGNED"


def test_gstin_status():
    assert mapping.gstin_status("27AABCS1234F1ZR", "IN") == ("27AABCS1234F1ZR", "VALID")
    assert mapping.gstin_status("24AAFCS2345P1Z7", "IN") == (None, "INVALID_QUARANTINED")  # wrong check char
    assert mapping.gstin_status("", "DE") == (None, "NOT_REGISTERED")


def _payable(**changes) -> dict:
    record = {"BUKRS": "MC01", "LIFNR": "0000300012", "GJAHR": "2026", "BELNR": "1900000001", "BUZEI": "001",
              "UMSKS": "", "UMSKZ": "", "AUGDT": "00000000", "AUGBL": "", "ZUONR": "4500012001", "BLART": "KR",
              "BUDAT": "20261220", "BLDAT": "20261218", "ZFBDT": "20261218", "ZTERM": "Z030", "NETDT": "20261117",
              "SHKZG": "H", "DMBTR": "116000.00", "HWAER": "INR", "WRBTR": "116000.00", "WAERS": "INR",
              "QBSHB": "2000.00", "XBLNR": "SGEW/26-27/0001", "SGTXT": "Spindle repair", "PRCTR": "0000101000",
              "BUPLA": "MH01", "MWSKZ": "G1", "AKONT": "0000211000", "NAME1": "Shree Ganesh Engineering Works",
              "LAND1": "IN", "ORT01": "Pune", "KTOKK": "ZDOM", "STCD3": "27AABCS1234F1ZR", "ZZ_ITEMSTATUS": "O",
              "ZZ_CGST_HSL": "9000.00", "ZZ_SGST_HSL": "9000.00", "ZZ_IGST_HSL": "0.00", "ZZ_UTGST_HSL": "0.00",
              "ZZ_CESS_HSL": "0.00", "ODQ_CHANGEMODE": "C", "ODQ_ENTITYCNTR": 1}
    record.update(changes)
    return record


def test_payable_mapping_example():
    [built] = mapping.build_ap([_payable()], CTX)
    entity = built.entity
    assert built.business_key == entity["payableId"] == "MC01-2026-1900000001-001"
    assert entity["amountLC"] == Decimal("-116000.00") and entity["debitCreditIndicator"] == "CREDIT"
    assert entity["gst"]["taxableValue"] == Decimal("100000.00")  # 116,000 + 2,000 TDS - 18,000 GST
    assert entity["vendorPan"] == "AABCS1234F" and entity["vendorStateCode"] == "27"
    assert (entity["daysPastDue"], entity["ageingBucket"]) == (36, "D31_60")
    message = {"id": 7, "batch_id": "BATCH-AP-202612231000-001",
               "payload": {"extractedAt": "2026-12-23T04:30:00Z"}}
    record = transform.to_record(DOMAINS["ap"], built, CTX, message)
    assert record["payable"]["lineage"]["kafkaOffset"] == "sap.raw.ap.v1:0:7"
    # the same content from another message keeps its idempotency key (lineage is not part of the key)
    resent = transform.to_record(DOMAINS["ap"], built, CTX, {**message, "id": 8})
    assert resent["idempotencyKey"] == record["idempotencyKey"]


def test_bank_statement_that_does_not_balance_is_quarantined():
    line = {"KUKEY": "00000001", "ESNUM": "00001", "SSBTR": "100.00", "ESBTR": "150.00", "KWBTR": "40.00",
            "EPVOZ": "H"}
    [finding] = mapping.check_bank([line], CTX)
    assert (finding.rule, finding.action) == ("DQ-031", "BLOCK")
    assert mapping.check_bank([{**line, "KWBTR": "50.00"}], CTX) == []


def test_budget_for_unknown_cost_centre_is_quarantined():
    row = {"OBJNR": "KSMCCA0000999999", "KOSTL": "0000999999"}
    assert mapping.check_budget([row], CTX)[0].error_code == "ERR-MAP-003"


def test_every_domain_has_a_destination():
    assert set(DOMAINS) == set(ENDPOINTS)
    assert find_domain("SRC-010") is find_domain("bank")


# End-to-end

@pytest.fixture
async def runner(clean):
    logs = io.StringIO()
    runtime = Runtime("domain-pipeline", log=JsonLogger("domain-pipeline", logs))
    clients = Clients(runtime)
    settings = get_settings()
    sap_admin = httpx.AsyncClient(base_url=settings.sap_base_url, timeout=60)
    yield runtime, clients, sap_admin
    await sap_admin.aclose()
    await clients.close()
    await runtime.close()


async def _generate(sap_admin, **body) -> dict:
    response = await sap_admin.post("/admin/sources/generate", json=body)
    response.raise_for_status()
    return response.json()["sources"]


async def _batches(runtime) -> dict[str, list[dict]]:
    async with runtime.engine.connect() as conn:
        rows = (await conn.execute(select(batch_runs).order_by(batch_runs.c.extract_started_at))).mappings().all()
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(row["domain"], []).append(dict(row))
    return grouped


async def _finsight_records(runtime, domain: str | None = None) -> list[dict]:
    engine = make_engine(get_settings().finsight_db_url, 1)
    query = "SELECT tenant_id, domain, business_key, version, payload FROM domain_records"
    if domain:
        query += " WHERE domain = :d"
    async with engine.connect() as conn:
        rows = [dict(row) for row in (await conn.execute(text(query), {"d": domain})).mappings()]
    await engine.dispose()
    return rows


def _report(batch_id: str) -> dict:
    return json.loads((Path(get_settings().reports_dir) / f"{batch_id}.json").read_text(encoding="utf-8"))


async def test_all_eleven_domains_flow_to_finsight_and_reconcile(runner):
    runtime, clients, sap_admin = runner
    await _generate(sap_admin, count=8, seed=21)
    summary = await cycle(runtime, clients, now=NOW)
    assert set(summary) == set(DOMAINS)
    batches = await _batches(runtime)
    records = await _finsight_records(runtime)
    for name, domain in DOMAINS.items():
        assert summary[name]["extract"]["status"] == "EXTRACTED", name
        [batch] = batches[name]
        assert batch["status"] in ("RECONCILED", "RECONCILED_WITH_EXCEPTIONS"), (name, batch["status"])
        stored = [record for record in records if record["domain"] == name]
        assert stored, name
        for record in stored:  # every record went to its company code's tenant
            assert record["tenant_id"] == f"TNT-MER-{record['payload']['companyCode']}-SBX"
        report = _report(batch["batch_id"])
        assert report["breaks"] == [] and report["recordsFoundInTarget"] == report["recordsExpectedInTarget"]
    # SRC-011: plan and actual rows of one key become one FinSight record
    budget_keys = len(COST_CENTRE_MASTER) * len(BUDGET_ELEMENTS) * 12
    assert len([record for record in records if record["domain"] == "budget"]) == budget_keys
    # the supplier with the wrong GSTIN check character is loaded, flagged and without a GSTIN
    payables = [record["payload"] for record in records if record["domain"] == "ap"]
    for payable in payables:
        if payable["vendorId"] == "300091":
            assert payable["gstinStatus"] == "INVALID_QUARANTINED" and payable["vendorGstin"] is None
    async with runtime.engine.connect() as conn:
        tokens = {row.provider: row for row in (await conn.execute(select(delta_tokens)))}
    for domain in DOMAINS.values():
        assert tokens[domain.provider].pending_batch_id is None
        if domain.delta:
            assert tokens[domain.provider].committed_token is not None


async def test_delta_sends_only_changes_and_resends_are_unchanged(runner):
    runtime, clients, sap_admin = runner
    po = DOMAINS["po"]
    await _generate(sap_admin, sources=["po", "budget"], count=6, seed=4)
    await cycle(runtime, clients, [po, DOMAINS["budget"]], now=NOW)
    first = {record["business_key"]: record for record in await _finsight_records(runtime, "po")}

    await _generate(sap_admin, sources=["po"], count=6, seed=5)
    summary = await cycle(runtime, clients, [po, DOMAINS["budget"]], now=NOW)
    extracted = summary["po"]["extract"]
    assert extracted["status"] == "EXTRACTED" and extracted["from_token"] is not None
    second = {record["business_key"]: record for record in await _finsight_records(runtime, "po")}
    assert set(first) <= set(second)
    assert any(record["version"] > 1 for record in second.values())  # goods receipts updated items

    # SRC-011 is a full extraction: the unchanged second read loads nothing new
    budget_batches = (await _batches(runtime))["budget"]
    assert len(budget_batches) == 2 and budget_batches[1]["from_token"] is None
    async with runtime.engine.connect() as conn:
        results = (await conn.execute(text(
            "SELECT result FROM message_queue WHERE batch_id = :b AND topic = 'finsight.ready.budget.v1'"),
            {"b": budget_batches[1]["batch_id"]})).scalars().all()
    assert results and all(result["unchanged"] == 1 and result["created"] == 0 for result in results)

    # nothing changed in SAP: the delta is empty and the token is committed as it is
    assert (await cycle(runtime, clients, [po], now=NOW))["po"]["extract"]["status"] == "EMPTY"


async def test_tampered_record_breaks_reconciliation_and_keeps_the_token(runner):
    runtime, clients, sap_admin = runner
    bank = DOMAINS["bank"]
    await _generate(sap_admin, sources=["bank"], count=2, seed=9)
    result = await extract.run_once(runtime, clients.sap, bank, now=NOW)
    await drain(transform.run_once, runtime, bank)
    await drain(load.run_once, runtime, clients.finsight, bank)
    [record] = (await _finsight_records(runtime, "bank"))[:1]
    response = await clients.admin_finsight.post("/admin/domain-tamper", json={
        "tenantId": record["tenant_id"], "domain": "bank", "businessKey": record["business_key"],
        "field": "amount", "deltaAmount": "1.50"})
    assert response.json() == {"updated": 1}
    assert await reconcile.run_once(runtime, clients.admin_finsight, bank) == 1
    batch = (await _batches(runtime))["bank"][0]
    assert batch["status"] == "BREAK"
    report = _report(result["batch_id"])
    assert report["breaks"] == [{"businessKey": record["business_key"], "errorCode": "ERR-RECON-002",
                                 "issue": "amount differs", "source": report["breaks"][0]["source"],
                                 "target": report["breaks"][0]["target"]}]
    async with runtime.engine.connect() as conn:
        token = (await conn.execute(select(delta_tokens).where(delta_tokens.c.provider == bank.provider))).one()
    assert token.committed_token is None and token.pending_batch_id is None  # next run repeats the delta


async def test_finsight_500_three_times_sends_units_to_the_dlq(runner):
    runtime, clients, sap_admin = runner
    ap = DOMAINS["ap"]
    await _generate(sap_admin, sources=["ap"], count=5, company_codes=["MC02"], seed=3)
    fault = {"mode": "500", "count": 3, "tenant": "TNT-MER-MC02-SBX", "retry_after": 1}
    (await clients.admin_finsight.post("/admin/faults", json=fault)).raise_for_status()
    await cycle(runtime, clients, [ap], now=NOW)
    async with runtime.engine.connect() as conn:
        parked = (await conn.execute(text(
            "SELECT error_code FROM message_queue WHERE topic = 'dlq.ap.v1' AND status = 'PARKED'"))).scalars().all()
    assert parked and set(parked) == {"ERR-LOAD-015"}
    [batch] = (await _batches(runtime))["ap"]
    assert batch["status"] == "RECONCILED_WITH_EXCEPTIONS"
    assert await _finsight_records(runtime, "ap") == []


async def _token(client: httpx.AsyncClient) -> str:
    settings = get_settings()
    response = await client.post("/oauth2/token", data={
        "grant_type": "client_credentials", "client_id": settings.finsight_client_id,
        "client_secret": settings.finsight_client_secret, "scope": "finsight.masterdata.write finsight.ap.write"})
    return response.json()["access_token"]


def _cost_centre_record(tenant: str = "TNT-MER-MC01-SBX") -> dict:
    [built] = mapping.build_costcentre([{
        "KOKRS": "MCCA", "KOSTL": "0000110100", "DATBI": "99991231", "DATAB": "20200101", "BUKRS": "MC01",
        "KOSAR": "F", "VERAK": "Rahul Patil", "KHINR": "PL01_PROD", "PRCTR": "0000101000", "WAERS": "INR",
        "SPRAS": "E", "KTEXT": "PL01 Machining", "LTEXT": "Pune plant - CNC machining shop",
        "ZZ_HIER_PATH": "MCCA/MCCA_MC01/MCCA_PL01/PL01_PROD", "ZZ_HIER_LEVEL": 5}], CTX)
    message = {"id": 1, "batch_id": "BATCH-CC-202612231000-001", "payload": {"extractedAt": "2026-12-23T04:30:00Z"}}
    record = transform.to_record(DOMAINS["costcentre"], built, CTX, message)
    record["costCentre"]["tenantId"] = tenant
    return load.wire_record(DOMAINS["costcentre"], record)


async def test_finsight_contract_checks_and_single_record_put(runner):
    _runtime, clients, _sap = runner
    http = clients.admin_finsight
    headers = {"Authorization": f"Bearer {await _token(http)}"}
    base = "/api/v2/tenants/TNT-MER-MC01-SBX"
    record = _cost_centre_record()

    created = await http.put(f"{base}/cost-centres/110100", json=record, headers=headers)
    assert created.status_code == 201 and created.json()["outcome"] == "CREATED"
    again = await http.put(f"{base}/cost-centres/110100", json=record, headers=headers)
    assert again.status_code == 200 and again.json()["outcome"] == "UNCHANGED"
    wrong_id = await http.put(f"{base}/cost-centres/110200", json=record, headers=headers)
    assert wrong_id.status_code == 400

    def batch(records, domain="costcentre"):
        return {"batchId": "BATCH-CC-202612231000-777", "sourceSystem": "S4H-MER-DEV", "domain": domain,
                "recordCount": len(records), "records": records}

    cases = [
        (batch([_cost_centre_record("TNT-MER-MC02-SBX")]), "INVALID_REQUEST"),   # cross-tenant guard
        (batch([record], domain="ap"), "INVALID_REQUEST"),                          # wrong domain for endpoint
        (batch([{**record, "costCentre": {**record["costCentre"], "validTo": "31-12-9999"}}]), "INVALID_DATE_FORMAT"),
    ]
    for body, code in cases:
        response = await http.post(f"{base}/cost-centres:batch", json=body,
                                   headers={**headers, "Idempotency-Key": f"k-{code}-{body['domain']}"})
        assert response.status_code == 400 and response.json()["error"]["code"] == code
    no_scope = await http.post(f"{base}/payables:batch", json=batch([record], "ap"),
                               headers={"Authorization": "Bearer nope", "Idempotency-Key": "x"})
    assert no_scope.status_code == 401
