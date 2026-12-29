"""Reconciliation Service: checks each batch for completeness and accuracy, then commits the delta token.

A batch is reconciled once none of its messages are still waiting in sap.raw.gl.v1 or
finsight.ready.gl.v1.
- Source: SAP control totals per document for the batch's delta range (ZFI_GL_RECON_SRV).
- Target: FinSight control totals for the same documents, asked per tenant.
- Expected in target: the source documents minus those parked in the business exception queue
  (beq.gl.v1) or the dead letter queue (dlq.gl.v1). Those are explained exceptions, listed in the report.

The status is RECONCILED, RECONCILED_WITH_EXCEPTIONS (only explained exceptions) or BREAK.
The pending delta token is committed only when the status is not BREAK. After a BREAK the next run
reads the same delta again, and FinSight idempotency turns lines that were already loaded into UNCHANGED.
"""
from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import httpx
from sqlalchemy import select, text, update

from sim.common import metrics, queue
from sim.common.time_windows import to_ist, utcnow
from sim.common.models import batch_runs, delta_tokens
from sim.common.reference_data import (
    DOMAIN, PROVIDER_GL, TOPIC_BEQ, TOPIC_DLQ, TOPIC_RAW, TOPIC_READY, tenant_for,
)
from sim.common.runtime import Runtime
from sim.extractor.worker import RECON_PATH

SERVICE = "reconciliation-service"
ZERO = Decimal("0.00")
TOLERANCE = Decimal("0.00")  # INR checksums must match exactly for every batch


def _format_inr(amount: Decimal) -> str:
    """Format with Indian digit grouping, for example "INR 24,17,89,342.30"."""
    sign = "-" if amount < 0 else ""
    whole, fraction = f"{abs(amount):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return f"INR {sign}{whole}.{fraction}"


def _seconds_between(start: datetime | None, end: datetime | None) -> float | None:
    return round((end - start).total_seconds(), 3) if start and end else None


def _total(documents, field: str) -> Decimal:
    return sum((document[field] for document in documents), ZERO)


async def update_gauges(runtime: Runtime) -> dict:
    """Publish queue lag, DLQ depth and business-exception-queue depth. Returns the queue depths."""
    async with runtime.engine.connect() as conn:
        depth = await queue.depth(conn)
    for topic, group in ((TOPIC_RAW, "cg-transformation-gl"), (TOPIC_READY, "cg-loader-gl")):
        waiting = depth.get((topic, "NEW"), 0) + depth.get((topic, "PROCESSING"), 0)
        metrics.queue_lag.labels(topic, "0", group).set(waiting)
    metrics.dlq_depth.labels(DOMAIN).set(depth.get((TOPIC_DLQ, "PARKED"), 0))
    metrics.beq_depth.labels(DOMAIN).set(depth.get((TOPIC_BEQ, "PARKED"), 0))
    return depth


async def _fetch_source_totals(sap: httpx.AsyncClient, batch: dict) -> dict[str, dict]:
    """Ask SAP for the control totals of the batch's delta range. Returns totals by document ID."""
    params = {"toToken": batch["to_token"]}
    if batch["from_token"]:
        params["fromToken"] = batch["from_token"]
    resp = await sap.get(RECON_PATH, params=params)
    resp.raise_for_status()
    source = {}
    for row in resp.json()["d"]["results"]:
        # Document ID as used in FinSight: company code (RBUKRS), fiscal year (GJAHR) and
        # document number (BELNR) without leading zeros.
        document_number = row["BELNR"].lstrip("0") or "0"
        document_id = f"{row['RBUKRS']}-{row['GJAHR']}-{document_number}"
        source[document_id] = {
            "company_code": row["RBUKRS"],
            "lines": int(row["LineCount"]),
            "debit": Decimal(row["DebitHSL"]),
            "credit": Decimal(row["CreditHSL"]),
        }
    return source


async def _fetch_batch_messages(runtime: Runtime, batch_id: str) -> list:
    """Return every queue message of the batch, on all topics, with the document it belongs to."""
    async with runtime.engine.connect() as conn:
        result = await conn.execute(text(
            """
            SELECT id, topic, status, error_code, result, created_at, done_at,
                   coalesce(payload->>'documentId', payload->>'documentKey') AS doc
              FROM message_queue WHERE batch_id = :b
            """), {"b": batch_id})
        return result.mappings().all()


def _parked_documents(messages: list, topic: str) -> dict[str, str]:
    """Return {document ID: error code} for the messages parked on `topic`."""
    return {
        message["doc"]: message["error_code"]
        for message in messages
        if message["topic"] == topic and message["status"] == "PARKED"
    }


async def _fetch_target_totals(finsight: httpx.AsyncClient,
                               documents_by_tenant: dict[str, list[str]]) -> dict[str, dict]:
    """Ask FinSight for the control totals of the documents, one call per tenant."""
    target: dict[str, dict] = {}
    for tenant, document_ids in documents_by_tenant.items():
        resp = await finsight.post("/admin/control-totals",
                                   json={"tenantId": tenant, "documentIds": document_ids})
        resp.raise_for_status()
        for document_id, totals in resp.json()["documents"].items():
            target[document_id] = {
                "lines": totals["lineCount"],
                "debit": Decimal(totals["debitLC"]),
                "credit": Decimal(totals["creditLC"]),
            }
    return target


def _compare_document(document_id: str, source: dict, target: dict | None) -> tuple[dict, Decimal] | None:
    """Compare one document. Returns (break entry, INR variance), or None when it matches."""
    if target is None:
        missing = {"documentId": document_id, "errorCode": "ERR-RECON-001", "issue": "missing in FinSight",
                   "sourceLines": source["lines"], "targetLines": 0}
        return missing, source["debit"] + source["credit"]
    if target["lines"] != source["lines"]:
        line_count = {"documentId": document_id, "errorCode": "ERR-RECON-001", "issue": "line count differs",
                      "sourceLines": source["lines"], "targetLines": target["lines"]}
        return line_count, ZERO
    debit_variance = abs(target["debit"] - source["debit"])
    credit_variance = abs(target["credit"] - source["credit"])
    if debit_variance > TOLERANCE or credit_variance > TOLERANCE:
        variance = debit_variance + credit_variance
        checksum = {"documentId": document_id, "errorCode": "ERR-RECON-002", "issue": "checksum variance",
                    "sourceDebit": f"{source['debit']:.2f}", "targetDebit": f"{target['debit']:.2f}",
                    "sourceCredit": f"{source['credit']:.2f}", "targetCredit": f"{target['credit']:.2f}",
                    "variance": f"{variance:.2f}"}
        return checksum, variance
    return None


def _find_breaks(expected: dict[str, dict], target: dict[str, dict]) -> tuple[list[dict], dict, Counter]:
    """Compare every expected document with FinSight.

    Returns (breaks, INR variance by company code, number of breaks by company code).
    """
    breaks = []
    variance_by_company: dict[str, Decimal] = defaultdict(lambda: ZERO)
    breaks_by_company: Counter = Counter()
    for document_id, source in expected.items():
        found = _compare_document(document_id, source, target.get(document_id))
        if found is None:
            continue
        entry, variance = found
        breaks.append(entry)
        variance_by_company[source["company_code"]] += variance
        breaks_by_company[source["company_code"]] += 1
    return breaks, variance_by_company, breaks_by_company


async def _count_parked_dlq(runtime: Runtime) -> int:
    """Number of messages parked in the dead letter queue across all batches."""
    async with runtime.engine.connect() as conn:
        result = await conn.execute(text(
            "SELECT count(*) FROM message_queue WHERE topic = :t AND status = 'PARKED'"), {"t": TOPIC_DLQ})
        return int(result.scalar_one())


def _build_report(runtime: Runtime, batch: dict, messages: list, source: dict[str, dict],
                  expected: dict[str, dict], target: dict[str, dict], tenants: list[str],
                  quarantined: dict[str, str], dead_lettered: dict[str, str], breaks: list[dict],
                  status: str, dlq_total: int) -> dict:
    """Build the reconciliation report written to reports/recon/<batchId>.json and .md."""
    settings = runtime.settings
    loaded = [
        message for message in messages
        if message["topic"] == TOPIC_READY and message["status"] == "DONE"
        and (message["result"] or {}).get("route") == "LOADED"
    ]
    tally = Counter()
    for message in loaded:
        for outcome in ("created", "updated", "unchanged"):
            tally[outcome] += int((message["result"] or {}).get(outcome, 0))

    # Timing: transformation ends with the last raw message; loading ends with the last ready or
    # DLQ message (a DLQ message parked without done_at counts by its creation time).
    raw_done = [message["done_at"] for message in messages
                if message["topic"] == TOPIC_RAW and message["done_at"]]
    ready_done = [message["done_at"] for message in messages
                  if message["topic"] in (TOPIC_READY, TOPIC_DLQ) and message["done_at"]]
    ready_done += [message["created_at"] for message in messages if message["topic"] == TOPIC_DLQ]
    if ready_done:
        load_done = max(ready_done)
    else:
        load_done = max(raw_done) if raw_done else batch["extract_finished_at"]
    total_seconds = _seconds_between(batch["extract_started_at"], load_done)

    source_lines = sum(document["lines"] for document in source.values())
    failed_lines = sum(source[key]["lines"] for key in quarantined if key in source)
    dlq_lines = sum(source[key]["lines"] for key in dead_lettered if key in source)
    target_lines = sum(document["lines"] for document in target.values())
    target_debit = _total(target.values(), "debit")
    target_credit = _total(target.values(), "credit")
    company_codes = ", ".join(sorted({document["company_code"] for document in source.values()}))
    exceptions = [{"documentId": key, "queue": "beq.gl.v1", "errorCode": code}
                  for key, code in quarantined.items()]
    exceptions += [{"documentId": key, "queue": "dlq.gl.v1", "errorCode": code}
                   for key, code in dead_lettered.items()]
    errors = Counter(list(quarantined.values()) + list(dead_lettered.values()))

    return {
        "batchId": batch["batch_id"],
        "extractionTimestamp": to_ist(batch["extract_started_at"]).isoformat(),
        "loadCompletionTimestamp": to_ist(load_done).isoformat() if load_done else None,
        "dataDomain": "General Ledger Journal Entries",
        "sourceSystem": f"SAP S/4HANA ({settings.environment}, Client {settings.sap_client}, "
                        f"Company Codes {company_codes})",
        "targetSystem": f"Zetheta FinSight (Tenants: {', '.join(sorted(tenants)) or '-'})",
        "extractionMethod": f"ODP Delta via CDS View {PROVIDER_GL} (SRC-001)",
        "deltaTokenPrevious": batch["from_token"] or "(initial load)",
        "deltaTokenCurrent": batch["to_token"],
        "documentsExtracted": len(source),
        "recordsExtractedFromSource": source_lines,
        "recordsFailedValidation": failed_lines,
        "recordsPassedValidation": source_lines - failed_lines,
        "recordsRoutedToDlq": dlq_lines,
        "recordsLoadedToTarget": tally["created"] + tally["updated"],
        "recordsSkippedIdempotentDuplicates": tally["unchanged"],
        "sourceChecksumDebit": _format_inr(_total(source.values(), "debit")),
        "sourceChecksumCredit": _format_inr(_total(source.values(), "credit")),
        "expectedTargetChecksumDebit": _format_inr(_total(expected.values(), "debit")),
        "expectedTargetChecksumCredit": _format_inr(_total(expected.values(), "credit")),
        "targetChecksumDebit": _format_inr(target_debit),
        "targetChecksumCredit": _format_inr(target_credit),
        "debitCreditBalanceVariance": _format_inr(abs(target_debit - target_credit)),
        "sourceTargetRecordCountVariance": source_lines - target_lines,
        "reconciliationStatus": status,
        "breaks": breaks,
        "exceptions": exceptions,
        "topErrors": [{"errorCode": code, "documents": count} for code, count in errors.most_common(3)],
        "dlqRecordsRoutedThisBatch": len(dead_lettered),
        "cumulativeDlqDepth": dlq_total,
        "totalProcessingSeconds": total_seconds,
        "extractionSeconds": _seconds_between(batch["extract_started_at"], batch["extract_finished_at"]),
        "transformationSeconds": (
            _seconds_between(batch["extract_finished_at"], max(raw_done)) if raw_done else None
        ),
        "loadingSeconds": _seconds_between(max(raw_done), load_done) if raw_done and load_done else None,
        "throughputRecordsPerSecond": round(source_lines / total_seconds, 1) if total_seconds else None,
        "reconciledAt": to_ist(utcnow()).isoformat(),
    }


async def _save_status(runtime: Runtime, batch: dict, status: str) -> None:
    """Store the batch status and settle the pending delta token in one transaction.

    The token is committed unless the batch broke; either way the pending token is cleared.
    """
    token_values = {"pending_token": None, "pending_batch_id": None}
    if status != "BREAK":
        token_values = {"committed_token": batch["to_token"], **token_values}
    async with runtime.engine.begin() as conn:
        await conn.execute(update(batch_runs).where(batch_runs.c.batch_id == batch["batch_id"])
                           .values(status=status, reconciled_at=utcnow()))
        pending_for_batch = ((delta_tokens.c.provider == PROVIDER_GL)
                             & (delta_tokens.c.pending_batch_id == batch["batch_id"]))
        await conn.execute(update(delta_tokens).where(pending_for_batch).values(**token_values))


def _update_recon_metrics(source: dict[str, dict], variance_by_company: dict,
                          breaks_by_company: Counter) -> None:
    for company_code in {document["company_code"] for document in source.values()}:
        metrics.recon_status.labels(DOMAIN, company_code).set(2 if breaks_by_company[company_code] else 0)
        metrics.recon_variance.labels(DOMAIN, company_code).set(float(variance_by_company[company_code]))
        metrics.recon_breaks.labels(DOMAIN, company_code).set(breaks_by_company[company_code])


async def reconcile_batch(runtime: Runtime, sap: httpx.AsyncClient, finsight: httpx.AsyncClient,
                          batch: dict) -> dict:
    """Reconcile one batch: compare SAP with FinSight, save the status, write the report.

    Returns the report dict. HTTP errors from SAP or FinSight are raised (the batch is retried later).
    """
    started = time.perf_counter()
    source = await _fetch_source_totals(sap, batch)
    messages = await _fetch_batch_messages(runtime, batch["batch_id"])
    quarantined = _parked_documents(messages, TOPIC_BEQ)
    dead_lettered = _parked_documents(messages, TOPIC_DLQ)

    expected = {key: document for key, document in source.items()
                if key not in quarantined and key not in dead_lettered}
    expected_by_tenant: dict[str, list[str]] = defaultdict(list)
    for key, document in expected.items():
        expected_by_tenant[tenant_for(document["company_code"], runtime.settings.environment)].append(key)
    target = await _fetch_target_totals(finsight, expected_by_tenant)

    breaks, variance_by_company, breaks_by_company = _find_breaks(expected, target)
    if breaks:
        status = "BREAK"
    elif quarantined or dead_lettered:
        status = "RECONCILED_WITH_EXCEPTIONS"
    else:
        status = "RECONCILED"
    dlq_total = await _count_parked_dlq(runtime)
    report = _build_report(runtime, batch, messages, source, expected, target, list(expected_by_tenant),
                           quarantined, dead_lettered, breaks, status, dlq_total)

    await _save_status(runtime, batch, status)
    _update_recon_metrics(source, variance_by_company, breaks_by_company)
    _write_report(runtime, report)

    log = runtime.log.error if status == "BREAK" else runtime.log.info
    if status == "BREAK":
        token_note = "; delta token kept, next run repeats the delta"
    else:
        token_note = "; delta token committed"
    log("recon.batch.completed",
        f"{status}: {len(source)} documents, {len(quarantined)} quarantined, {len(dead_lettered)} in DLQ, "
        f"{len(breaks)} breaks" + token_note,
        correlation_id=batch["correlation_id"], batch_id=batch["batch_id"],
        record_count=report["recordsExtractedFromSource"],
        duration_ms=int((time.perf_counter() - started) * 1000),
        error_code=breaks[0]["errorCode"] if breaks else None)
    return report


# (label in the Markdown report, key in the report dict), in display order
_REPORT_LABELS = [
    ("Batch ID", "batchId"),
    ("Extraction Timestamp", "extractionTimestamp"),
    ("Load Completion Timestamp", "loadCompletionTimestamp"),
    ("Data Domain", "dataDomain"),
    ("Source System", "sourceSystem"),
    ("Target System", "targetSystem"),
    ("Extraction Method", "extractionMethod"),
    ("Delta Token (Previous)", "deltaTokenPrevious"),
    ("Delta Token (Current)", "deltaTokenCurrent"),
    ("Records Extracted from Source", "recordsExtractedFromSource"),
    ("Records Passed Validation", "recordsPassedValidation"),
    ("Records Failed Validation", "recordsFailedValidation"),
    ("Records Routed to DLQ", "recordsRoutedToDlq"),
    ("Records Loaded to Target", "recordsLoadedToTarget"),
    ("Records Skipped (Idempotent Duplicates)", "recordsSkippedIdempotentDuplicates"),
    ("Source Checksum (SUM of HSL where DRCRK=S)", "sourceChecksumDebit"),
    ("Source Checksum (SUM of HSL where DRCRK=H)", "sourceChecksumCredit"),
    ("Expected in Target, Debit (source minus explained exceptions)", "expectedTargetChecksumDebit"),
    ("Expected in Target, Credit (source minus explained exceptions)", "expectedTargetChecksumCredit"),
    ("Target Checksum (SUM of amountLC where type=DEBIT)", "targetChecksumDebit"),
    ("Target Checksum (SUM of amountLC where type=CREDIT)", "targetChecksumCredit"),
    ("Debit-Credit Balance Variance", "debitCreditBalanceVariance"),
    ("Source-Target Record Count Variance", "sourceTargetRecordCountVariance"),
    ("Reconciliation Status", "reconciliationStatus"),
    ("DLQ Records Routed This Batch", "dlqRecordsRoutedThisBatch"),
    ("Cumulative DLQ Depth", "cumulativeDlqDepth"),
    ("Total Processing Duration (s)", "totalProcessingSeconds"),
    ("Extraction Duration (s)", "extractionSeconds"),
    ("Transformation Duration (s)", "transformationSeconds"),
    ("Loading Duration (s)", "loadingSeconds"),
    ("Throughput (records/s)", "throughputRecordsPerSecond"),
]


def _write_report(runtime: Runtime, report: dict) -> None:
    """Write the report as <batchId>.md (human-readable table) and <batchId>.json."""
    folder = Path(runtime.settings.reports_dir)
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"# Reconciliation report {report['batchId']}", "", "| Field | Value |", "|---|---|"]
    lines += [f"| {label} | {report.get(key)} |" for label, key in _REPORT_LABELS]
    for error in report["topErrors"]:
        lines.append(f"| Top Error: {error['errorCode']} | {error['documents']} document(s) |")
    if report["breaks"]:
        lines += ["", "## Breaks", "", "| Document | Error | Issue | Detail |", "|---|---|---|---|"]
        for entry in report["breaks"]:
            detail = {key: value for key, value in entry.items()
                      if key not in ("documentId", "errorCode", "issue")}
            lines.append(f"| {entry['documentId']} | {entry['errorCode']} | {entry['issue']} | {detail} |")
    if report["exceptions"]:
        lines += ["", "## Explained exceptions", "", "| Document | Queue | Error |", "|---|---|---|"]
        lines += [f"| {exception['documentId']} | {exception['queue']} | {exception['errorCode']} |"
                  for exception in report["exceptions"]]
    (folder / f"{report['batchId']}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    report_json = json.dumps(report, indent=2, default=str)
    (folder / f"{report['batchId']}.json").write_text(report_json, encoding="utf-8")


async def run_once(runtime: Runtime, sap: httpx.AsyncClient, finsight: httpx.AsyncClient) -> int:
    """Reconcile every extracted batch whose messages are all processed. Returns how many were reconciled."""
    async with runtime.engine.begin() as conn:
        swept = await queue.sweep_stuck(conn, runtime.settings.stuck_message_seconds)
    if swept:
        runtime.log.warn("recon.queue.swept", f"{swept} messages stuck in PROCESSING returned to NEW")
    await update_gauges(runtime)
    async with runtime.engine.connect() as conn:
        # Only GL batches; the other domains are reconciled by sim/domains/reconcile.py
        waiting = (select(batch_runs)
                   .where(batch_runs.c.status.in_(["EXTRACTED", "REPLAYING"]), batch_runs.c.domain == DOMAIN)
                   .order_by(batch_runs.c.extract_started_at))
        batches = (await conn.execute(waiting)).mappings().all()
    reconciled = 0
    for batch in batches:
        async with runtime.engine.connect() as conn:
            if await queue.pending_for_batch(conn, batch["batch_id"], [TOPIC_RAW, TOPIC_READY]):
                continue
        await reconcile_batch(runtime, sap, finsight, dict(batch))
        reconciled += 1
    if reconciled:
        await update_gauges(runtime)
    return reconciled


def make_clients(runtime: Runtime) -> tuple[httpx.AsyncClient, httpx.AsyncClient]:
    """Create the (SAP, FinSight) HTTP clients the reconciler uses. The caller closes them."""
    settings = runtime.settings
    sap = httpx.AsyncClient(base_url=settings.sap_base_url, auth=(settings.sap_user, settings.sap_password),
                            headers={"sap-client": settings.sap_client}, timeout=60)
    finsight = httpx.AsyncClient(base_url=settings.finsight_base_url, timeout=30)
    return sap, finsight
