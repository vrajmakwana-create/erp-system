"""Transformation Engine for the GL domain: reads sap.raw.gl.v1 and writes finsight.ready.gl.v1.

For each document message: apply the known fixes (currency typos, control characters in texts),
run the data quality rules, then route the document:
    LOAD  map it to FinSight records (checked against the FinSight contract) and publish them;
    BEQ   business exception queue: the document is quarantined, other documents keep flowing;
    DLQ   dead letter queue: configuration problem or a message that cannot be processed.
The output message and the acknowledgement of the input message are written in one transaction.
"""
from __future__ import annotations

import time
from decimal import Decimal

from pydantic import ValidationError

from sim.common import metrics, queue
from sim.common.errors import error_class
from sim.common.reference_data import DOMAIN, TOPIC_BEQ, TOPIC_DLQ, TOPIC_RAW, TOPIC_READY, tenant_for
from sim.common.runtime import Runtime
from sim.common.time_windows import today_ist
from sim.common.transforms import TransformationError
from sim.transformer.dq import Finding, apply_fixes, check_document, route
from sim.transformer.mapping import map_document

SERVICE = "transformation-engine"


def _control(line_count: int, debit_total: Decimal, credit_total: Decimal) -> dict:
    """Control totals that travel with a message so later stages can check nothing was lost."""
    return {"lines": line_count, "debitLC": f"{debit_total:.2f}", "creditLC": f"{credit_total:.2f}"}


def _raw_control(lines: list[dict]) -> dict:
    """Control totals of raw SAP lines. Amounts that are not numbers are left out."""
    debit_total = credit_total = Decimal("0")
    for line in lines:
        try:
            amount = abs(Decimal(str(line.get("HSL"))))
        except Exception:
            continue
        if line.get("DRCRK") == "S":  # SAP: S = debit, H = credit
            debit_total += amount
        else:
            credit_total += amount
    return _control(len(lines), debit_total, credit_total)


def _records_control(records: list[dict]) -> dict:
    """Control totals of mapped FinSight records (local currency amounts)."""
    debit_total = credit_total = Decimal(0)
    for record in records:
        entry = record["journalEntry"]
        if entry["debitCreditIndicator"] == "DEBIT":
            debit_total += abs(Decimal(entry["amountLC"]))
        elif entry["debitCreditIndicator"] == "CREDIT":
            credit_total += abs(Decimal(entry["amountLC"]))
    return _control(len(records), debit_total, credit_total)


def _evaluate(
    message: dict, lines: list[dict], today, environment: str
) -> tuple[str, list[Finding], list[dict]]:
    """Fix, check and (when the document can be loaded) map one document.

    Returns (decision, findings, records). Any mapping or data error sends the document to the DLQ.
    """
    doc = message["payload"]
    records: list[dict] = []
    try:
        findings = apply_fixes(lines)
        findings += check_document(lines, today)
        decision = route(findings)
        if decision == "LOAD":
            records, warnings = map_document({**doc, "lines": lines}, environment=environment,
                                             batch_id=message["batch_id"], message_id=message["id"],
                                             topic=TOPIC_RAW)
            findings += warnings
    except (TransformationError, ValidationError, KeyError, ValueError, TypeError) as exc:
        error_code = getattr(exc, "error_code", "ERR-MAP-014")
        findings = [Finding("-", error_code, "DLQ", f"{type(exc).__name__}: {str(exc)[:500]}")]
        decision = "DLQ"
    return decision, findings, records


async def _publish_result(
    conn,
    message: dict,
    decision: str,
    findings: list[Finding],
    blocking: list[Finding],
    records: list[dict],
    lines: list[dict],
    environment: str,
) -> None:
    """Publish the document to the ready topic, BEQ or DLQ, and acknowledge the input message."""
    doc = message["payload"]
    company_code = doc.get("companyCode")
    if decision == "LOAD":
        first_entry = records[0]["journalEntry"]
        ready_payload = {
            "tenantId": first_entry["tenantId"],
            "documentId": first_entry["documentId"],
            "companyCode": company_code,
            "changeSeq": doc.get("changeSeq"),
            "extractedAt": doc.get("extractedAt"),
            "control": _records_control(records),
            "records": records,
        }
        await queue.publish(conn, TOPIC_READY, message["msg_key"], ready_payload,
                            message["batch_id"], message["correlation_id"])
    else:
        topic = TOPIC_BEQ if decision == "BEQ" else TOPIC_DLQ
        parked_payload = {
            "stage": "transform",
            "documentId": doc.get("documentKey", "?"),
            "companyCode": company_code,
            "tenantId": tenant_for(company_code, environment) if company_code else None,
            "control": _raw_control(lines),
            "rawMessageId": message["id"],
            "document": doc,
        }
        await queue.publish(conn, topic, message["msg_key"], parked_payload,
                            message["batch_id"], message["correlation_id"], status="PARKED",
                            error_code=blocking[0].error_code,
                            error_detail=[finding.as_dict() for finding in blocking])
    await queue.ack(conn, [message["id"]],
                    {"route": decision, "findings": [finding.as_dict() for finding in findings]})


def _report(
    runtime: Runtime,
    message: dict,
    decision: str,
    findings: list[Finding],
    blocking: list[Finding],
    records: list[dict],
    lines: list[dict],
    duration_ms: int,
) -> None:
    """Update metrics and write the log lines for one processed document."""
    doc = message["payload"]
    doc_key = doc.get("documentKey", "?")
    company_code = doc.get("companyCode")
    if decision == "LOAD":
        metrics.records_processed.labels(DOMAIN, company_code or "NONE", "transform").inc(len(records))
        for finding in findings:
            runtime.log.warn("transform.record.warning", f"{doc_key} {finding.rule}: {finding.message}",
                             correlation_id=message["correlation_id"], batch_id=message["batch_id"],
                             company_code=company_code, error_code=finding.error_code, sap_document=doc_key)
        return

    for finding in blocking:
        metrics.errors_total.labels(DOMAIN, company_code or "NONE", error_class(finding.error_code),
                                    finding.error_code).inc()
    if decision == "BEQ":
        event, queue_name = "transform.record.quarantined", "beq"
    else:
        event, queue_name = "transform.record.dead_lettered", "dlq"
    # The same rule and message can come from several lines; list each once, in order
    reasons = "; ".join(dict.fromkeys(f"{finding.rule} {finding.message}" for finding in blocking))
    runtime.log.warn(event, f"{doc_key} -> {queue_name}: {reasons}",
                     correlation_id=message["correlation_id"], batch_id=message["batch_id"],
                     company_code=company_code, record_count=len(lines), duration_ms=duration_ms,
                     error_code=blocking[0].error_code, sap_document=doc_key)


async def run_once(runtime: Runtime, limit: int = 100, today=None) -> int:
    """Process up to `limit` raw document messages. Returns how many messages were claimed.

    `today` is the IST calendar date used by the "no future posting" rule (defaults to today).
    """
    async with runtime.engine.begin() as conn:
        messages = await queue.claim(conn, TOPIC_RAW, limit)
    if not messages:
        return 0
    today = today or today_ist()
    environment = runtime.settings.environment
    for message in messages:
        started = time.perf_counter()
        lines = [dict(line) for line in message["payload"].get("lines", [])]
        decision, findings, records = _evaluate(message, lines, today, environment)
        blocking = [finding for finding in findings if finding.action in ("BLOCK", "DLQ")]
        async with runtime.engine.begin() as conn:
            await _publish_result(conn, message, decision, findings, blocking, records, lines, environment)
        duration_ms = int((time.perf_counter() - started) * 1000)
        _report(runtime, message, decision, findings, blocking, records, lines, duration_ms)
    return len(messages)


async def drain(runtime: Runtime) -> int:
    """Run the transformer until the raw topic is empty. Returns the number of messages processed."""
    total = 0
    while (claimed := await run_once(runtime)) > 0:
        total += claimed
    return total
