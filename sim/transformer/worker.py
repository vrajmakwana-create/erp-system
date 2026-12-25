"""Transformation Engine for the GL domain: sap.raw.gl.v1 -> finsight.ready.gl.v1.

Per document: fix step (DQ-006 typo table, DQ-039 text) -> data quality rules (D5) -> route:
LOAD (map with MAP-GL-*, validate against the DST-001 contract), BEQ (business exception queue,
document quarantined, other documents keep flowing) or DLQ (configuration / poison message).
The output message and the input acknowledgement are written in one transaction.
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


def _raw_control(lines: list[dict]) -> dict:
    debit = credit = Decimal("0")
    for ln in lines:
        try:
            a = abs(Decimal(str(ln.get("HSL"))))
        except Exception:
            continue
        if ln.get("DRCRK") == "S":
            debit += a
        else:
            credit += a
    return {"lines": len(lines), "debitLC": f"{debit:.2f}", "creditLC": f"{credit:.2f}"}


async def run_once(rt: Runtime, limit: int = 100, today=None) -> int:
    async with rt.engine.begin() as conn:
        msgs = await queue.claim(conn, TOPIC_RAW, limit)
    if not msgs:
        return 0
    today = today or today_ist()
    env = rt.settings.environment
    for m in msgs:
        t0 = time.perf_counter()
        doc = m["payload"]
        doc_key = doc.get("documentKey", "?")
        cc = doc.get("companyCode")
        lines = [dict(ln) for ln in doc.get("lines", [])]
        records: list[dict] = []
        try:
            findings = apply_fixes(lines)
            findings += check_document(lines, today)
            decision = route(findings)
            if decision == "LOAD":
                records, warns = map_document({**doc, "lines": lines}, environment=env, batch_id=m["batch_id"],
                                              message_id=m["id"], topic=TOPIC_RAW)
                findings += warns
        except (TransformationError, ValidationError, KeyError, ValueError, TypeError) as exc:
            code = getattr(exc, "error_code", "ERR-MAP-014")
            findings = [Finding("-", code, "DLQ", f"{type(exc).__name__}: {str(exc)[:500]}")]
            decision = "DLQ"

        blocking = [f for f in findings if f.action in ("BLOCK", "DLQ")]
        async with rt.engine.begin() as conn:
            if decision == "LOAD":
                debit = sum((abs(Decimal(r["journalEntry"]["amountLC"])) for r in records
                             if r["journalEntry"]["debitCreditIndicator"] == "DEBIT"), Decimal(0))
                credit = sum((abs(Decimal(r["journalEntry"]["amountLC"])) for r in records
                              if r["journalEntry"]["debitCreditIndicator"] == "CREDIT"), Decimal(0))
                je0 = records[0]["journalEntry"]
                await queue.publish(conn, TOPIC_READY, m["msg_key"], {
                    "tenantId": je0["tenantId"], "documentId": je0["documentId"], "companyCode": cc,
                    "changeSeq": doc.get("changeSeq"), "extractedAt": doc.get("extractedAt"),
                    "control": {"lines": len(records), "debitLC": f"{debit:.2f}", "creditLC": f"{credit:.2f}"},
                    "records": records,
                }, m["batch_id"], m["correlation_id"])
            else:
                topic = TOPIC_BEQ if decision == "BEQ" else TOPIC_DLQ
                await queue.publish(conn, topic, m["msg_key"], {
                    "stage": "transform", "documentId": doc_key, "companyCode": cc,
                    "tenantId": tenant_for(cc, env) if cc else None,
                    "control": _raw_control(lines), "rawMessageId": m["id"], "document": doc,
                }, m["batch_id"], m["correlation_id"], status="PARKED", error_code=blocking[0].error_code,
                    error_detail=[f.as_dict() for f in blocking])
            await queue.ack(conn, [m["id"]], {"route": decision, "findings": [f.as_dict() for f in findings]})

        ms = int((time.perf_counter() - t0) * 1000)
        if decision == "LOAD":
            metrics.records_processed.labels(DOMAIN, cc or "NONE", "transform").inc(len(records))
            for f in findings:
                rt.log.warn("transform.record.warning", f"{doc_key} {f.rule}: {f.message}", correlation_id=m["correlation_id"],
                            batch_id=m["batch_id"], company_code=cc, error_code=f.error_code, sap_document=doc_key)
        else:
            for f in blocking:
                metrics.errors_total.labels(DOMAIN, cc or "NONE", error_class(f.error_code), f.error_code).inc()
            rt.log.warn("transform.record.quarantined" if decision == "BEQ" else "transform.record.dead_lettered",
                        f"{doc_key} -> {'beq' if decision == 'BEQ' else 'dlq'}: "
                        + "; ".join(dict.fromkeys(f"{f.rule} {f.message}" for f in blocking)),
                        correlation_id=m["correlation_id"], batch_id=m["batch_id"], company_code=cc,
                        record_count=len(lines), duration_ms=ms, error_code=blocking[0].error_code, sap_document=doc_key)
    return len(msgs)


async def drain(rt: Runtime) -> int:
    total = 0
    while (n := await run_once(rt)) > 0:
        total += n
    return total

