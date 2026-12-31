"""FinSight Loader: reads finsight.ready.gl.v1 and posts the records to FinSight, per tenant.

Each call carries at most `loader_max_records_per_call` records (1,000 by default). All lines of one
document always travel in the same call, because FinSight checks per document that debits equal credits.

What happens after a call, by Outcome kind:
- ok: FinSight returns a result per record; documents with a rejected line go to dlq.gl.v1.
- dlq: every document of the call goes to dlq.gl.v1 with the loader error code.
- pause: the messages go back to the queue untouched (circuit open, tenant locked, maintenance).
"""
from __future__ import annotations

import hashlib
import json
import time
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import text

from sim.common import metrics, queue
from sim.common.errors import FINSIGHT_CODE_TO_ERR, error_class
from sim.common.time_windows import finsight_drain_share, in_finsight_maintenance, to_ist, utcnow
from sim.common.models import load_calls
from sim.common.reference_data import DOMAIN, SOURCE_SYSTEM, TOPIC_DLQ, TOPIC_READY
from sim.common.runtime import Runtime
from sim.loader.client import FinSightClient, Outcome

SERVICE = "finsight-loader"
_NUMBER_FIELDS = ("amountLC", "amountTC", "amountGC")
_GST_FIELDS = ("taxableValue", "cgst", "sgst", "igst", "utgst", "cess")


def to_wire(record: dict) -> dict:
    """Return a copy of the record with amounts as JSON numbers, as the FinSight contract expects.

    Amounts have at most 11 digits and 2 decimals, so the float json writes reads back exactly as
    a Decimal.
    """
    entry = dict(record["journalEntry"])
    for name in _NUMBER_FIELDS:
        entry[name] = float(Decimal(entry[name]))
    if entry.get("gst"):
        entry["gst"] = {
            key: (float(Decimal(value)) if key in _GST_FIELDS else value)
            for key, value in entry["gst"].items()
        }
    return {**record, "journalEntry": entry}


async def _loader_batch_id(runtime: Runtime) -> str:
    async with runtime.engine.connect() as conn:
        seq = int((await conn.execute(text("SELECT nextval('loader_batch_seq')"))).scalar_one())
    # Loader batch IDs use suffixes 500-999 so they never equal an extraction batch ID (000-499).
    return f"BATCH-GL-{to_ist(utcnow()):%Y%m%d%H%M}-{500 + seq % 500:03d}"


def _chunks(messages: list[dict], max_records: int) -> list[list[dict]]:
    """Group messages into calls of at most `max_records` records without splitting a message."""
    chunks: list[list[dict]] = []
    current: list[dict] = []
    size = 0
    for message in messages:
        record_count = len(message["payload"]["records"])
        if current and size + record_count > max_records:
            chunks.append(current)
            current, size = [], 0
        current.append(message)
        size += record_count
    if current:
        chunks.append(current)
    return chunks


async def _dead_letter(runtime: Runtime, messages: list[dict], code: str, detail) -> None:
    """Park the messages in dlq.gl.v1 with `code`, mark them FAILED, then count and log each one."""
    async with runtime.engine.begin() as conn:
        for message in messages:
            payload = message["payload"]
            await queue.publish(conn, TOPIC_DLQ, message["msg_key"], {
                "stage": "load", "documentId": payload["documentId"], "companyCode": payload["companyCode"],
                "tenantId": payload["tenantId"], "control": payload["control"],
                "readyMessageId": message["id"], "ready": payload,
            }, message["batch_id"], message["correlation_id"], status="PARKED", error_code=code,
                error_detail=detail)
            await queue.ack(conn, [message["id"]], {"route": "DLQ", "errorCode": code}, status="FAILED")
    for message in messages:
        payload = message["payload"]
        company_code = payload["companyCode"]
        metrics.errors_total.labels(DOMAIN, company_code, error_class(code), code).inc()
        runtime.log.error("load.record.dead_lettered", f"{payload['documentId']} -> dlq.gl.v1 ({code})",
                          correlation_id=message["correlation_id"], batch_id=message["batch_id"],
                          company_code=company_code, record_count=len(payload["records"]),
                          error_code=code, sap_document=payload["documentId"])


def _sort_results(chunk: list[dict], results_by_line: dict, batch_id: str,
                  finsight_batch_id) -> tuple[dict[int, dict], dict[str, list[tuple[dict, dict]]]]:
    """Split the chunk's messages into loaded ones and ones with a rejected line.

    Returns (ack results by message id, rejected (message, result) pairs by loader error code).
    A document with any rejected line counts as rejected as a whole.
    """
    loaded_results: dict[int, dict] = {}
    rejected: dict[str, list[tuple[dict, dict]]] = defaultdict(list)
    for message in chunk:
        tally = {"created": 0, "updated": 0, "unchanged": 0}
        rejection = None
        for record in message["payload"]["records"]:
            result = results_by_line.get(record["journalEntry"]["lineItemId"])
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
            loaded_results[message["id"]] = {"route": "LOADED", "loaderBatchId": batch_id,
                                             "finsightBatchId": finsight_batch_id, **tally}
    return loaded_results, rejected


async def _finish_loaded_chunk(runtime: Runtime, finsight: FinSightClient, tenant: str, chunk: list[dict],
                               batch_id: str, record_count: int, outcome: Outcome, correlation_id: str,
                               duration_ms: int) -> str:
    """Handle an accepted call: acknowledge loaded documents, dead-letter rejected ones.

    Returns the FinSight batch ID.
    """
    finsight_batch_id = outcome.body.get("finsightBatchId")
    status = await finsight.batch_status(tenant, batch_id)
    counts = status["counts"] if status else None
    results = await finsight.batch_records(tenant, batch_id)
    results_by_line = {result["businessKey"]: result for result in results}
    loaded_results, rejected = _sort_results(chunk, results_by_line, batch_id, finsight_batch_id)

    async with runtime.engine.begin() as conn:
        await queue.ack_each(conn, loaded_results)
    for code, items in rejected.items():
        await _dead_letter(runtime, [message for message, _ in items], code, [result for _, result in items])
        if code == "ERR-LOAD-004":
            runtime.log.error("load.duplicate.alert",
                              "DUPLICATE_ENTRY with a different payload (DQ-030): not overwritten",
                              correlation_id=correlation_id, batch_id=batch_id, error_code=code)

    loaded = [message for message in chunk if message["id"] in loaded_results]
    for message in loaded:
        company_code = message["payload"]["companyCode"]
        metrics.records_processed.labels(DOMAIN, company_code, "load").inc(len(message["payload"]["records"]))
        metrics.last_load_ts.labels(DOMAIN, company_code).set(time.time())
    rejected_count = sum(len(items) for items in rejected.values())
    runtime.log.info("load.batch.completed",
                     f"{tenant}: {len(loaded)} documents loaded, {rejected_count} rejected, counts {counts}",
                     correlation_id=correlation_id, batch_id=batch_id, record_count=record_count,
                     duration_ms=duration_ms, attempts=outcome.attempts, tenant=tenant)
    return finsight_batch_id


async def _load_chunk(runtime: Runtime, finsight: FinSightClient, tenant: str, chunk: list[dict]) -> str:
    """Send one chunk to FinSight, route the result and record the call. Returns the Outcome kind."""
    records = [to_wire(record) for message in chunk for record in message["payload"]["records"]]
    batch_id = await _loader_batch_id(runtime)
    correlation_id = chunk[0]["correlation_id"]
    body = {"batchId": batch_id, "sourceSystem": SOURCE_SYSTEM[runtime.settings.environment], "domain": "gl",
            "extractedAt": min(message["payload"]["extractedAt"] for message in chunk),
            "recordCount": len(records), "records": records}
    raw_body = json.dumps(body, separators=(",", ":")).encode()
    # One batch key per call. Retries of this call reuse it (FinSight replays the stored response);
    # a later call with the same records gets a new key, and record-level keys make them UNCHANGED.
    record_keys = "|".join(sorted(record["idempotencyKey"] for record in records))
    idempotency_key = hashlib.sha256((batch_id + "|" + record_keys).encode()).hexdigest()
    started = time.perf_counter()
    outcome = await finsight.post_batch(tenant, raw_body, idempotency_key, batch_id, correlation_id)
    duration_ms = int((time.perf_counter() - started) * 1000)

    finsight_batch_id = None
    if outcome.kind == "ok":
        finsight_batch_id = await _finish_loaded_chunk(
            runtime, finsight, tenant, chunk, batch_id, len(records), outcome, correlation_id, duration_ms)
    elif outcome.kind == "dlq":
        detail = {"message": outcome.message, "status": outcome.status, "timeline": outcome.timeline}
        await _dead_letter(runtime, chunk, outcome.error_code, detail)
    else:
        async with runtime.engine.begin() as conn:
            await queue.release(conn, [message["id"] for message in chunk])
        runtime.log.warn("load.tenant.paused",
                         f"{tenant}: {outcome.message}; {len(chunk)} documents returned to queue",
                         correlation_id=correlation_id, batch_id=batch_id, error_code=outcome.error_code,
                         tenant=tenant)

    call_outcome = outcome.kind.upper() if outcome.kind != "pause" else "PAUSED"
    async with runtime.engine.begin() as conn:
        await conn.execute(load_calls.insert().values(
            loader_batch_id=batch_id, tenant_id=tenant, finsight_batch_id=finsight_batch_id,
            record_count=len(records), outcome=call_outcome, error_code=outcome.error_code))
    return outcome.kind


async def _release(runtime: Runtime, message_ids: list[int]) -> None:
    async with runtime.engine.begin() as conn:
        await queue.release(conn, message_ids)


async def run_once(runtime: Runtime, finsight: FinSightClient, limit: int = 200, now=None) -> int:
    """Claim up to `limit` ready messages and load them. Returns how many messages were finished.

    Does nothing during the FinSight maintenance window. Messages put back on the queue because a
    tenant paused are not counted.
    """
    now = now or utcnow()
    if in_finsight_maintenance(now):
        metrics.set_pause(DOMAIN, "finsight_maintenance")
        return 0
    # Right after FinSight maintenance, resume at half rate (smaller passes and calls) for 15 minutes
    share = finsight_drain_share(now)
    limit = max(1, int(limit * share))
    max_records = max(1, int(runtime.settings.loader_max_records_per_call * share))
    async with runtime.engine.begin() as conn:
        messages = await queue.claim(conn, TOPIC_READY, limit)
    if not messages:
        return 0

    # The same document version can be delivered twice (DQ-029): send it once, acknowledge the copies.
    first_seen: dict[tuple, int] = {}
    unique: list[dict] = []
    duplicates: dict[int, dict] = {}
    for message in messages:
        payload = message["payload"]
        key = (payload["tenantId"], payload["documentId"], payload.get("changeSeq"))
        if key in first_seen:
            duplicates[message["id"]] = {"route": "DUPLICATE", "duplicateOf": first_seen[key]}
        else:
            first_seen[key] = message["id"]
            unique.append(message)
    if duplicates:
        async with runtime.engine.begin() as conn:
            await queue.ack_each(conn, duplicates)

    by_tenant: dict[str, list[dict]] = defaultdict(list)
    for message in unique:
        by_tenant[message["payload"]["tenantId"]].append(message)
    released = 0
    for tenant, tenant_messages in by_tenant.items():
        breaker = runtime.breaker(f"cb-finsight-{tenant}")
        chunks = _chunks(tenant_messages, max_records)
        for i, chunk in enumerate(chunks):
            if breaker.state == "open":
                remaining = [message["id"] for later in chunks[i:] for message in later]
                await _release(runtime, remaining)
                released += len(remaining)
                break
            if await _load_chunk(runtime, finsight, tenant, chunk) == "pause":
                # _load_chunk already released this chunk; release the chunks after it too.
                remaining = [message["id"] for later in chunks[i + 1:] for message in later]
                await _release(runtime, remaining)
                released += len(remaining) + len(chunk)
                break
    metrics.set_pause(DOMAIN, None)
    return len(messages) - released  # loaded, dead-lettered or acknowledged as duplicates


async def drain(runtime: Runtime, finsight: FinSightClient, max_rounds: int = 1000) -> int:
    """Call run_once until nothing is left (or `max_rounds` is reached). Returns the total finished."""
    total = 0
    for _ in range(max_rounds):
        finished = await run_once(runtime, finsight)
        if finished == 0:
            break
        total += finished
    return total
