"""Reconciliation for SRC-002..SRC-012, with the same outcome rules as the GL Reconciliation Service.

A batch is checked once none of its messages wait in sap.raw.<domain>.v1 or finsight.ready.<domain>.v1.
- Source: the records SAP delivered in the batch, with control values computed from the SAP fields
  (for example DMBTR signed by SHKZG for payables, KWBTR signed by EPVOZ for bank lines).
- Target: the same records in FinSight with the matching fields, asked per tenant.
- Expected: source minus the units parked in beq.<domain>.v1 or dlq.<domain>.v1 (explained exceptions).
A record missing in FinSight is ERR-RECON-001, a different value ERR-RECON-002. Status RECONCILED,
RECONCILED_WITH_EXCEPTIONS or BREAK; the pending token is committed unless the batch broke.
Reports go to reports/recon/<batchId>.md and .json.
"""
from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import httpx
from sqlalchemy import select, text, update

from sim.common import metrics, queue
from sim.common.models import batch_runs, delta_tokens
from sim.common.reference_data import tenant_for
from sim.common.runtime import Runtime
from sim.common.time_windows import to_ist, utcnow
from sim.domains.registry import Domain
from sim.domains.transform import context_for


async def _messages(runtime: Runtime, batch_id: str) -> list[dict]:
    async with runtime.engine.connect() as conn:
        result = await conn.execute(text(
            "SELECT id, topic, status, error_code, payload, result FROM message_queue WHERE batch_id = :b ORDER BY id"),
            {"b": batch_id})
        return [dict(row) for row in result.mappings()]


def source_values(domain: Domain, raw_messages: list[dict], environment: str) -> dict[str, dict]:
    """{business key: {"company", "unit", "values": {field: Decimal}}} computed from the raw SAP records.

    A unit that cannot be mapped is skipped: the transformer dead-letters it, so it is an explained exception.
    """
    source: dict[str, dict] = {}
    for message in raw_messages:
        payload = message["payload"]
        try:
            built = domain.build(payload["records"], context_for(payload, environment))
        except Exception:
            continue
        for item in built:
            source[item.business_key] = {"company": item.company_code, "unit": payload["unitKey"],
                                         "values": item.source}
    return source


async def _target_values(finsight: httpx.AsyncClient, domain: Domain, keys_by_tenant: dict[str, list[str]],
                         fields: list[str]) -> dict[str, dict]:
    target: dict[str, dict] = {}
    for tenant, keys in keys_by_tenant.items():
        resp = await finsight.post("/admin/domain-control-totals", json={
            "tenantId": tenant, "domain": domain.name, "businessKeys": keys, "fields": fields})
        resp.raise_for_status()
        target.update(resp.json()["records"])
    return target


def compare(expected: dict[str, dict], target: dict[str, dict]) -> list[dict]:
    breaks = []
    for key, source in expected.items():
        stored = target.get(key)
        if stored is None:
            breaks.append({"businessKey": key, "errorCode": "ERR-RECON-001", "issue": "missing in FinSight"})
            continue
        for field_name, value in source["values"].items():
            found = stored.get(field_name)
            if found is None or Decimal(str(found)) != value:
                breaks.append({"businessKey": key, "errorCode": "ERR-RECON-002", "issue": f"{field_name} differs",
                               "source": f"{value}", "target": f"{found}"})
    return breaks


async def reconcile_batch(runtime: Runtime, finsight: httpx.AsyncClient, domain: Domain, batch: dict) -> dict:
    environment = runtime.settings.environment
    messages = await _messages(runtime, batch["batch_id"])
    raw = [message for message in messages if message["topic"] == domain.topic_raw]
    parked = {message["payload"]["unitKey"]: (message["topic"], message["error_code"]) for message in messages
              if message["topic"] in (domain.topic_beq, domain.topic_dlq) and message["status"] == "PARKED"}
    source = source_values(domain, raw, environment)
    expected = {key: value for key, value in source.items() if value["unit"] not in parked}
    keys_by_tenant: dict[str, list[str]] = defaultdict(list)
    for key, value in expected.items():
        keys_by_tenant[tenant_for(value["company"], environment)].append(key)
    fields = sorted({name for value in expected.values() for name in value["values"]})
    target = await _target_values(finsight, domain, keys_by_tenant, fields)
    breaks = compare(expected, target)
    status = "BREAK" if breaks else ("RECONCILED_WITH_EXCEPTIONS" if parked else "RECONCILED")

    tally = defaultdict(int)
    for message in messages:
        if message["topic"] == domain.topic_ready and (message["result"] or {}).get("route") == "LOADED":
            for outcome in ("created", "updated", "unchanged"):
                tally[outcome] += int(message["result"].get(outcome, 0))
    report = {
        "batchId": batch["batch_id"], "dataDomain": f"{domain.endpoint.title} ({domain.source_id} -> {domain.endpoint.dst_id})",
        "extractionTimestamp": to_ist(batch["extract_started_at"]).isoformat(),
        "extractionMethod": f"{'ODP delta' if domain.delta else 'Full extraction'} via {domain.provider}",
        "deltaTokenPrevious": batch["from_token"] or ("(initial load)" if domain.delta else "(full)"),
        "deltaTokenCurrent": batch["to_token"], "unitsExtracted": batch["docs_extracted"],
        "recordsExtractedFromSource": batch["lines_extracted"], "recordsExpectedInTarget": len(expected),
        "recordsFoundInTarget": len([key for key in expected if key in target]),
        "recordsCreated": tally["created"], "recordsUpdated": tally["updated"],
        "recordsSkippedIdempotentDuplicates": tally["unchanged"], "comparedFields": fields,
        "reconciliationStatus": status, "breaks": breaks,
        "exceptions": [{"unitKey": unit, "queue": topic, "errorCode": code} for unit, (topic, code) in parked.items()],
        "reconciledAt": to_ist(utcnow()).isoformat(),
    }

    token_values = {"pending_token": None, "pending_batch_id": None}
    if status != "BREAK" and domain.delta:
        token_values["committed_token"] = batch["to_token"]
    async with runtime.engine.begin() as conn:
        await conn.execute(update(batch_runs).where(batch_runs.c.batch_id == batch["batch_id"])
                           .values(status=status, reconciled_at=utcnow()))
        await conn.execute(update(delta_tokens).where(
            (delta_tokens.c.provider == domain.provider) & (delta_tokens.c.pending_batch_id == batch["batch_id"]))
            .values(**token_values))
    for company_code in {value["company"] for value in source.values()}:
        company_breaks = sum(1 for entry in breaks if source.get(entry["businessKey"], {}).get("company") == company_code)
        metrics.recon_status.labels(domain.name, company_code).set(2 if company_breaks else 0)
        metrics.recon_breaks.labels(domain.name, company_code).set(company_breaks)
    _write_report(runtime, report)
    log = runtime.log.error if status == "BREAK" else runtime.log.info
    log("recon.batch.completed", f"{domain.name} {status}: {len(expected)} records expected, {len(parked)} units "
        f"parked, {len(breaks)} breaks" + ("; delta token kept" if status == "BREAK" else ""),
        domain=domain.name, correlation_id=batch["correlation_id"], batch_id=batch["batch_id"],
        error_code=breaks[0]["errorCode"] if breaks else None)
    return report


def _write_report(runtime: Runtime, report: dict) -> None:
    folder = Path(runtime.settings.reports_dir)
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"# Reconciliation report {report['batchId']}", "", "| Field | Value |", "|---|---|"]
    lines += [f"| {key} | {value} |" for key, value in report.items() if key not in ("breaks", "exceptions")]
    if report["breaks"]:
        lines += ["", "## Breaks", "", "| Business key | Error | Issue | Source | Target |", "|---|---|---|---|---|"]
        lines += [f"| {entry['businessKey']} | {entry['errorCode']} | {entry['issue']} | {entry.get('source', '')} | "
                  f"{entry.get('target', '')} |" for entry in report["breaks"]]
    if report["exceptions"]:
        lines += ["", "## Explained exceptions", "", "| Unit | Queue | Error |", "|---|---|---|"]
        lines += [f"| {entry['unitKey']} | {entry['queue']} | {entry['errorCode']} |" for entry in report["exceptions"]]
    (folder / f"{report['batchId']}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (folder / f"{report['batchId']}.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")


async def run_once(runtime: Runtime, finsight: httpx.AsyncClient, domain: Domain) -> int:
    """Reconcile every finished batch of `domain`. Returns how many were reconciled."""
    async with runtime.engine.connect() as conn:
        batches = (await conn.execute(
            select(batch_runs).where(batch_runs.c.status.in_(["EXTRACTED", "REPLAYING"]),
                                     batch_runs.c.domain == domain.name)
            .order_by(batch_runs.c.extract_started_at))).mappings().all()
    reconciled = 0
    for batch in batches:
        async with runtime.engine.connect() as conn:
            if await queue.pending_for_batch(conn, batch["batch_id"], [domain.topic_raw, domain.topic_ready]):
                continue
        await reconcile_batch(runtime, finsight, domain, dict(batch))
        reconciled += 1
    return reconciled
