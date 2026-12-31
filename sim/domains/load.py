"""Loading for SRC-002..SRC-012: reads finsight.ready.<domain>.v1 and posts to DST-002..DST-012.

Same rules as the GL loader (sim/loader/worker.py) and the same client (sim/loader/client.py), so the
retry policy per FinSight error is identical: at most 1,000 records per call, one call per tenant, a unit
never split across calls, nothing sent during the FinSight maintenance window.
- ok: per-record results; a unit with a rejected record goes to dlq.<domain>.v1, the rest is acknowledged;
- dlq: every unit of the call goes to dlq.<domain>.v1 with the loader error code;
- pause: the messages go back to the queue untouched.
"""
from __future__ import annotations

import hashlib
import json
import time
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import text

from sim.common import metrics, queue
from sim.common.errors import FINSIGHT_CODE_TO_ERR, error_class
from sim.common.models import load_calls
from sim.common.reference_data import SOURCE_SYSTEM
from sim.common.runtime import Runtime
from sim.common.time_windows import finsight_drain_share, in_finsight_maintenance, to_ist, utcnow
from sim.domains.registry import Domain
from sim.loader.client import FinSightClient
from sim.loader.worker import _chunks


def to_wire(value: Any) -> Any:
    """JSON form FinSight expects: numbers as JSON numbers, dates as ISO strings."""
    if isinstance(value, dict):
        return {key: to_wire(item) for key, item in value.items()}
    if isinstance(value, list):
        return [to_wire(item) for item in value]
    if isinstance(value, Decimal):
        return float(value)  # at most 15 significant digits, so the float reads back as the same decimal
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def wire_record(domain: Domain, record: dict) -> dict:
    """Validate a queued record against the contract again and convert it to the wire form."""
    return to_wire(domain.endpoint.record.model_validate(record).model_dump(mode="python"))


async def _loader_batch_id(runtime: Runtime, domain: Domain) -> str:
    async with runtime.engine.connect() as conn:
        sequence = int((await conn.execute(text("SELECT nextval('loader_batch_seq')"))).scalar_one())
    return f"BATCH-{domain.prefix}-{to_ist(utcnow()):%Y%m%d%H%M}-{500 + sequence % 500:03d}"


async def _dead_letter(runtime: Runtime, domain: Domain, messages: list[dict], code: str, detail) -> None:
    async with runtime.engine.begin() as conn:
        for message in messages:
            payload = message["payload"]
            await queue.publish(conn, domain.topic_dlq, message["msg_key"], {
                "stage": "load", "unitKey": payload["unitKey"], "companyCode": payload["companyCode"],
                "tenantId": payload["tenantId"], "readyMessageId": message["id"], "ready": payload,
            }, message["batch_id"], message["correlation_id"], status="PARKED", error_code=code, error_detail=detail)
            await queue.ack(conn, [message["id"]], {"route": "DLQ", "errorCode": code}, status="FAILED")
    for message in messages:
        payload = message["payload"]
        metrics.errors_total.labels(domain.name, payload["companyCode"], error_class(code), code).inc()
        runtime.log.error("load.record.dead_lettered", f"{domain.name} {payload['unitKey']} -> {domain.topic_dlq} ({code})",
                          domain=domain.name, correlation_id=message["correlation_id"], batch_id=message["batch_id"],
                          company_code=payload["companyCode"], record_count=len(payload["records"]), error_code=code)


async def _load_chunk(runtime: Runtime, finsight: FinSightClient, domain: Domain, tenant: str,
                      chunk: list[dict]) -> str:
    """Send one chunk, route the result and record the call. Returns the outcome kind."""
    records = [wire_record(domain, record) for message in chunk for record in message["payload"]["records"]]
    batch_id = await _loader_batch_id(runtime, domain)
    correlation_id = chunk[0]["correlation_id"]
    body = {"batchId": batch_id, "sourceSystem": SOURCE_SYSTEM[runtime.settings.environment], "domain": domain.name,
            "extractedAt": min(message["payload"]["extractedAt"] for message in chunk),
            "recordCount": len(records), "records": records}
    raw_body = json.dumps(body, separators=(",", ":")).encode()
    record_keys = "|".join(sorted(record["idempotencyKey"] for record in records))
    idempotency_key = hashlib.sha256((batch_id + "|" + record_keys).encode()).hexdigest()
    outcome = await finsight.post_batch(tenant, raw_body, idempotency_key, batch_id, correlation_id,
                                        resource=domain.endpoint.resource)

    finsight_batch_id = None
    if outcome.kind == "ok":
        finsight_batch_id = outcome.body.get("finsightBatchId")
        results = {result["businessKey"]: result for result in await finsight.batch_records(tenant, batch_id)}
        loaded: dict[int, dict] = {}
        rejected: dict[str, list[tuple[dict, dict]]] = defaultdict(list)
        for message in chunk:
            tally = {"created": 0, "updated": 0, "unchanged": 0, "deleted": 0}
            rejection = None
            for key in message["payload"]["businessKeys"]:
                result = results.get(key)
                if result is None:
                    continue
                if result["outcome"] == "REJECTED":
                    rejection = result
                else:
                    tally[result["outcome"].lower()] += 1
            if rejection is not None:
                code = FINSIGHT_CODE_TO_ERR.get(rejection.get("errorCode") or "", "ERR-LOAD-003")
                rejected[code].append((message, rejection))
            else:
                loaded[message["id"]] = {"route": "LOADED", "loaderBatchId": batch_id,
                                         "finsightBatchId": finsight_batch_id, **tally}
        async with runtime.engine.begin() as conn:
            await queue.ack_each(conn, loaded)
        for code, items in rejected.items():
            await _dead_letter(runtime, domain, [message for message, _ in items], code, [result for _, result in items])
        for message in chunk:
            if message["id"] in loaded:
                company_code = message["payload"]["companyCode"]
                metrics.records_processed.labels(domain.name, company_code, "load").inc(len(message["payload"]["records"]))
                metrics.last_load_ts.labels(domain.name, company_code).set(time.time())
        runtime.log.info("load.batch.completed",
                         f"{domain.name} {tenant}: {len(loaded)} units loaded, "
                         f"{sum(len(items) for items in rejected.values())} rejected",
                         domain=domain.name, correlation_id=correlation_id, batch_id=batch_id, record_count=len(records),
                         attempts=outcome.attempts, tenant=tenant)
    elif outcome.kind == "dlq":
        detail = {"message": outcome.message, "status": outcome.status, "timeline": outcome.timeline}
        await _dead_letter(runtime, domain, chunk, outcome.error_code, detail)
    else:
        async with runtime.engine.begin() as conn:
            await queue.release(conn, [message["id"] for message in chunk])
        runtime.log.warn("load.tenant.paused", f"{domain.name} {tenant}: {outcome.message}; "
                         f"{len(chunk)} units returned to queue", domain=domain.name, correlation_id=correlation_id, batch_id=batch_id,
                         error_code=outcome.error_code, tenant=tenant)

    async with runtime.engine.begin() as conn:
        await conn.execute(load_calls.insert().values(
            loader_batch_id=batch_id, tenant_id=tenant, finsight_batch_id=finsight_batch_id,
            record_count=len(records), outcome="PAUSED" if outcome.kind == "pause" else outcome.kind.upper(),
            error_code=outcome.error_code))
    return outcome.kind


async def run_once(runtime: Runtime, finsight: FinSightClient, domain: Domain, limit: int = 200,
                   now: datetime | None = None) -> int:
    """Claim up to `limit` ready messages of `domain` and load them. Returns how many were finished.

    Right after FinSight maintenance the pass and the calls are halved for 15 minutes (drain ramp).
    """
    now = now or utcnow()
    if in_finsight_maintenance(now):
        metrics.set_pause(domain.name, "finsight_maintenance")
        return 0
    share = finsight_drain_share(now)
    limit = max(1, int(limit * share))
    max_records = max(1, int(runtime.settings.loader_max_records_per_call * share))
    async with runtime.engine.begin() as conn:
        messages = await queue.claim(conn, domain.topic_ready, limit)
    if not messages:
        return 0
    by_tenant: dict[str, list[dict]] = defaultdict(list)
    for message in messages:
        by_tenant[message["payload"]["tenantId"]].append(message)
    released = 0
    for tenant, tenant_messages in by_tenant.items():
        breaker = runtime.breaker(f"cb-finsight-{tenant}")
        chunks = _chunks(tenant_messages, max_records)
        for index, chunk in enumerate(chunks):
            if breaker.state == "open":
                remaining = [message["id"] for later in chunks[index:] for message in later]
                async with runtime.engine.begin() as conn:
                    await queue.release(conn, remaining)
                released += len(remaining)
                break
            if await _load_chunk(runtime, finsight, domain, tenant, chunk) == "pause":
                remaining = [message["id"] for later in chunks[index + 1:] for message in later]
                async with runtime.engine.begin() as conn:
                    await queue.release(conn, remaining)
                released += len(remaining) + len(chunk)
                break
    return len(messages) - released
