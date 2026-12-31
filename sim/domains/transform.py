"""Transformation for SRC-002..SRC-012: reads sap.raw.<domain>.v1 and writes finsight.ready.<domain>.v1.

For each unit message: run the domain's data quality checks, then route it like the GL transformer does:
    LOAD  map every SAP record to a FinSight record (validated against sim/domain_contracts.py) and publish;
    BEQ   business exception queue beq.<domain>.v1: quarantined, other units keep flowing;
    DLQ   dead letter queue dlq.<domain>.v1: cannot be mapped (missing field, bad date, unknown tenant, ...).
Each record gets the lineage block and an Idempotency-Key = SHA-256('S4H|domain|businessKey|contentHash'),
so the same content always has the same key and an unchanged resend is UNCHANGED in FinSight.
The output message and the acknowledgement of the input are written in one transaction.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime

from pydantic import ValidationError

from sim.common import metrics, queue
from sim.common.errors import error_class
from sim.common.reference_data import TRANSFORM_VERSION, tenant_for
from sim.common.runtime import Runtime
from sim.common.time_windows import to_ist
from sim.common.transforms import TransformationError
from sim.domains.mapping import Built, Context
from sim.domains.registry import Domain
from sim.transformer.dq import Finding, route


def context_for(payload: dict, environment: str) -> Context:
    """Mapping context of a raw message: the as-of date is the extraction date in IST."""
    extracted = datetime.fromisoformat(payload["extractedAt"].replace("Z", "+00:00"))
    return Context(environment=environment, as_of=to_ist(extracted).date())


def content_hash(entity: dict) -> str:
    body = {key: value for key, value in entity.items() if key != "lineage"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def to_record(domain: Domain, built: Built, ctx: Context, message: dict) -> dict:
    """Wrap a Built entity into a FinSight record: tenant, lineage, idempotency key, envelope."""
    payload = message["payload"]
    entity = {"tenantId": tenant_for(built.company_code, ctx.environment), "companyCode": built.company_code,
              **built.entity}
    entity["lineage"] = {
        "sapDocumentNumber": built.lineage["sapDocumentNumber"], "companyCode": built.company_code,
        "fiscalYear": built.lineage["fiscalYear"], "lineItem": built.lineage["lineItem"],
        "extractionBatchId": message["batch_id"], "kafkaOffset": f"{domain.topic_raw}:0:{message['id']}",
        "transformVersion": TRANSFORM_VERSION, "finsightRecordId": None, "sourceEndpoint": domain.source_id,
        "sourceObject": built.lineage["sourceObject"], "extractedAt": payload["extractedAt"],
    }
    key_source = f"S4H|{domain.name}|{built.business_key}|{content_hash(entity)}"
    record = {"idempotencyKey": hashlib.sha256(key_source.encode()).hexdigest(), "changeType": "UPSERT",
              domain.endpoint.record_field: entity}
    # Check against the FinSight contract; the queue keeps the JSON form (amounts as exact strings)
    return domain.endpoint.record.model_validate(record).model_dump(mode="json")


def evaluate(domain: Domain, message: dict, environment: str) -> tuple[str, list[Finding], list[dict], list[Built]]:
    """Check and (when loadable) map one unit. Returns (decision, findings, records, built)."""
    payload = message["payload"]
    records_in = payload["records"]
    try:
        ctx = context_for(payload, environment)
        findings = domain.check(records_in, ctx)
        decision = route(findings)
        built = domain.build(records_in, ctx) if decision == "LOAD" else []
        records = [to_record(domain, item, ctx, message) for item in built]
    except (TransformationError, ValidationError, KeyError, ValueError, TypeError) as exc:
        code = getattr(exc, "error_code", "ERR-MAP-014")
        return "DLQ", [Finding("-", code, "DLQ", f"{type(exc).__name__}: {str(exc)[:500]}")], [], []
    return decision, findings, records, built


async def _publish(conn, domain: Domain, message: dict, decision: str, findings: list[Finding],
                   blocking: list[Finding], records: list[dict], built: list[Built], environment: str) -> None:
    payload = message["payload"]
    company_code = payload.get("companyCode")
    tenant_id = tenant_for(company_code, environment) if company_code else None
    if decision == "LOAD":
        ready = {"tenantId": tenant_id, "unitKey": payload["unitKey"], "companyCode": company_code,
                 "extractedAt": payload["extractedAt"], "businessKeys": [item.business_key for item in built],
                 "records": records}
        await queue.publish(conn, domain.topic_ready, message["msg_key"], ready, message["batch_id"],
                            message["correlation_id"])
    else:
        parked = {"stage": "transform", "unitKey": payload["unitKey"], "companyCode": company_code,
                  "tenantId": tenant_id, "rawMessageId": message["id"], "raw": payload}
        await queue.publish(conn, domain.topic_beq if decision == "BEQ" else domain.topic_dlq, message["msg_key"],
                            parked, message["batch_id"], message["correlation_id"], status="PARKED",
                            error_code=blocking[0].error_code, error_detail=[item.as_dict() for item in blocking])
    await queue.ack(conn, [message["id"]], {"route": decision, "findings": [item.as_dict() for item in findings]})


async def run_once(runtime: Runtime, domain: Domain, limit: int = 100) -> int:
    """Process up to `limit` raw messages of `domain`. Returns how many were claimed."""
    async with runtime.engine.begin() as conn:
        messages = await queue.claim(conn, domain.topic_raw, limit)
    environment = runtime.settings.environment
    for message in messages:
        decision, findings, records, built = evaluate(domain, message, environment)
        blocking = [item for item in findings if item.action in ("BLOCK", "DLQ")]
        async with runtime.engine.begin() as conn:
            await _publish(conn, domain, message, decision, findings, blocking, records, built, environment)
        unit = message["payload"].get("unitKey", "?")
        company_code = message["payload"].get("companyCode") or "NONE"
        if decision == "LOAD":
            metrics.records_processed.labels(domain.name, company_code, "transform").inc(len(records))
            for finding in findings:
                runtime.log.warn("transform.record.warning", f"{domain.name} {unit} {finding.rule}: {finding.message}",
                                 domain=domain.name, correlation_id=message["correlation_id"], batch_id=message["batch_id"],
                                 company_code=company_code, error_code=finding.error_code)
            continue
        for finding in blocking:
            metrics.errors_total.labels(domain.name, company_code, error_class(finding.error_code),
                                        finding.error_code).inc()
        queue_name = domain.topic_beq if decision == "BEQ" else domain.topic_dlq
        reasons = "; ".join(dict.fromkeys(f"{item.rule} {item.message}" for item in blocking))
        runtime.log.warn("transform.record.quarantined" if decision == "BEQ" else "transform.record.dead_lettered",
                         f"{domain.name} {unit} -> {queue_name}: {reasons}", domain=domain.name, correlation_id=message["correlation_id"],
                         batch_id=message["batch_id"], company_code=company_code, error_code=blocking[0].error_code)
    return len(messages)
