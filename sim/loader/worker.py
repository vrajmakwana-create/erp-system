"""FinSight Loader for DST-001: finsight.ready.gl.v1 -> FinSight, per tenant, max 1,000 records per call.

Lines of one document always travel in the same call (FinSight checks JE-BALANCE per document).
Outcomes per call: OK -> per-record results from SUP-03, rejected documents go to dlq.gl.v1;
DLQ -> every document of the call goes to dlq.gl.v1 with the D4 error code;
PAUSE -> messages go back to the queue untouched (circuit open, tenant locked, maintenance).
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
from sim.common.guardrails import in_finsight_maintenance, to_ist, utcnow
from sim.common.models import load_calls
from sim.common.reference_data import DOMAIN, SOURCE_SYSTEM, TOPIC_DLQ, TOPIC_READY
from sim.common.runtime import Runtime
from sim.loader.client import FinSightClient

SERVICE = "finsight-loader"
_NUMBER_FIELDS = ("amountLC", "amountTC", "amountGC")
_GST_FIELDS = ("taxableValue", "cgst", "sgst", "igst", "utgst", "cess")


def to_wire(record: dict) -> dict:
    """Amounts travel as JSON numbers (contract type `number`, scale 2). Values are at most 11 digits
    with 2 decimals, so the float written by json is exact when read back as Decimal."""
    je = dict(record["journalEntry"])
    for f in _NUMBER_FIELDS:
        je[f] = float(Decimal(je[f]))
    if je.get("gst"):
        je["gst"] = {k: (float(Decimal(v)) if k in _GST_FIELDS else v) for k, v in je["gst"].items()}
    return {**record, "journalEntry": je}


async def _loader_batch_id(rt: Runtime) -> str:
    async with rt.engine.connect() as conn:
        seq = int((await conn.execute(text("SELECT nextval('loader_batch_seq')"))).scalar_one())
    # Loader batch IDs use suffixes 500-999 so they never equal an extraction batch ID (000-499)
    return f"BATCH-GL-{to_ist(utcnow()):%Y%m%d%H%M}-{500 + seq % 500:03d}"


def _chunks(msgs: list[dict], max_records: int) -> list[list[dict]]:
    out: list[list[dict]] = []
    cur: list[dict] = []
    size = 0
    for m in msgs:
        n = len(m["payload"]["records"])
        if cur and size + n > max_records:
            out.append(cur)
            cur, size = [], 0
        cur.append(m)
        size += n
    if cur:
        out.append(cur)
    return out


async def _dead_letter(rt: Runtime, msgs: list[dict], code: str, detail) -> None:
    async with rt.engine.begin() as conn:
        for m in msgs:
            await queue.publish(conn, TOPIC_DLQ, m["msg_key"], {
                "stage": "load", "documentId": m["payload"]["documentId"], "companyCode": m["payload"]["companyCode"],
                "tenantId": m["payload"]["tenantId"], "control": m["payload"]["control"],
                "readyMessageId": m["id"], "ready": m["payload"],
            }, m["batch_id"], m["correlation_id"], status="PARKED", error_code=code, error_detail=detail)
            await queue.ack(conn, [m["id"]], {"route": "DLQ", "errorCode": code}, status="FAILED")
    for m in msgs:
        metrics.errors_total.labels(DOMAIN, m["payload"]["companyCode"], error_class(code), code).inc()
        rt.log.error("load.record.dead_lettered", f"{m['payload']['documentId']} -> dlq.gl.v1 ({code})",
                     correlation_id=m["correlation_id"], batch_id=m["batch_id"], company_code=m["payload"]["companyCode"],
                     record_count=len(m["payload"]["records"]), error_code=code, sap_document=m["payload"]["documentId"])


async def _load_chunk(rt: Runtime, fs: FinSightClient, tenant: str, chunk: list[dict]) -> str:
    records = [to_wire(r) for m in chunk for r in m["payload"]["records"]]
    batch_id = await _loader_batch_id(rt)
    corr = chunk[0]["correlation_id"]
    body = {"batchId": batch_id, "sourceSystem": SOURCE_SYSTEM[rt.settings.environment], "domain": "gl",
            "extractedAt": min(m["payload"]["extractedAt"] for m in chunk), "recordCount": len(records),
            "records": records}
    raw = json.dumps(body, separators=(",", ":")).encode()
    # Batch key: one per call. Retries of this call reuse it (FinSight replays the stored response);
    # a later call with the same records gets a new key and record-level keys make it UNCHANGED.
    idem = hashlib.sha256((batch_id + "|" + "|".join(sorted(r["idempotencyKey"] for r in records))).encode()).hexdigest()
    t0 = time.perf_counter()
    outcome = await fs.post_batch(tenant, raw, idem, batch_id, corr)
    ms = int((time.perf_counter() - t0) * 1000)

    counts = None
    fs_batch = None
    if outcome.kind == "ok":
        fs_batch = outcome.body.get("finsightBatchId")
        status = await fs.batch_status(tenant, batch_id)
        counts = status["counts"] if status else None
        results = await fs.batch_records(tenant, batch_id)
        by_line = {r["businessKey"]: r for r in results}
        ok_results: dict[int, dict] = {}
        rejected: dict[str, list[dict]] = defaultdict(list)
        for m in chunk:
            tally = {"created": 0, "updated": 0, "unchanged": 0}
            rej = None
            for rec in m["payload"]["records"]:
                res = by_line.get(rec["journalEntry"]["lineItemId"])
                if res is None:
                    continue
                if res["outcome"] == "REJECTED":
                    rej = res
                else:
                    tally[res["outcome"].lower()] += 1
            if rej is not None:
                rejected[FINSIGHT_CODE_TO_ERR.get(rej.get("errorCode") or "", "ERR-LOAD-003")].append((m, rej))
            else:
                ok_results[m["id"]] = {"route": "LOADED", "loaderBatchId": batch_id, "finsightBatchId": fs_batch, **tally}
        async with rt.engine.begin() as conn:
            await queue.ack_each(conn, ok_results)
        for code, items in rejected.items():
            await _dead_letter(rt, [m for m, _ in items], code, [r for _, r in items])
            if code == "ERR-LOAD-004":
                rt.log.error("load.duplicate.alert", "DUPLICATE_ENTRY with a different payload (DQ-030): not overwritten",
                             correlation_id=corr, batch_id=batch_id, error_code=code)
        loaded = [m for m in chunk if m["id"] in ok_results]
        for m in loaded:
            cc = m["payload"]["companyCode"]
            metrics.records_processed.labels(DOMAIN, cc, "load").inc(len(m["payload"]["records"]))
            metrics.last_load_ts.labels(DOMAIN, cc).set(time.time())
        rt.log.info("load.batch.completed", f"{tenant}: {len(loaded)} documents loaded, "
                    f"{sum(len(v) for v in rejected.values())} rejected, counts {counts}",
                    correlation_id=corr, batch_id=batch_id, record_count=len(records), duration_ms=ms,
                    attempts=outcome.attempts, tenant=tenant)
    elif outcome.kind == "dlq":
        await _dead_letter(rt, chunk, outcome.error_code, {"message": outcome.message, "status": outcome.status,
                                                           "timeline": outcome.timeline})
    else:
        async with rt.engine.begin() as conn:
            await queue.release(conn, [m["id"] for m in chunk])
        rt.log.warn("load.tenant.paused", f"{tenant}: {outcome.message}; {len(chunk)} documents returned to queue",
                    correlation_id=corr, batch_id=batch_id, error_code=outcome.error_code, tenant=tenant)

    async with rt.engine.begin() as conn:
        await conn.execute(load_calls.insert().values(
            loader_batch_id=batch_id, tenant_id=tenant, finsight_batch_id=fs_batch, record_count=len(records),
            outcome=outcome.kind.upper() if outcome.kind != "pause" else "PAUSED", error_code=outcome.error_code,
            counts=counts))
    return outcome.kind


async def run_once(rt: Runtime, fs: FinSightClient, limit: int = 200, now=None) -> int:
    now = now or utcnow()
    if in_finsight_maintenance(now):
        metrics.set_pause(DOMAIN, "finsight_maintenance")
        return 0
    async with rt.engine.begin() as conn:
        msgs = await queue.claim(conn, TOPIC_READY, limit)
    if not msgs:
        return 0

    # Duplicate delivery of the same document version (DQ-029): send once, acknowledge the copies
    seen: dict[tuple, int] = {}
    unique: list[dict] = []
    dupes: dict[int, dict] = {}
    for m in msgs:
        key = (m["payload"]["tenantId"], m["payload"]["documentId"], m["payload"].get("changeSeq"))
        if key in seen:
            dupes[m["id"]] = {"route": "DUPLICATE", "duplicateOf": seen[key]}
        else:
            seen[key] = m["id"]
            unique.append(m)
    if dupes:
        async with rt.engine.begin() as conn:
            await queue.ack_each(conn, dupes)

    by_tenant: dict[str, list[dict]] = defaultdict(list)
    for m in unique:
        by_tenant[m["payload"]["tenantId"]].append(m)
    released = 0
    for tenant, tmsgs in by_tenant.items():
        cb = rt.breaker(f"cb-finsight-{tenant}")
        chunks = _chunks(tmsgs, rt.settings.loader_max_records_per_call)
        for i, chunk in enumerate(chunks):
            if cb.state == "open":
                rest = [m["id"] for c in chunks[i:] for m in c]
                async with rt.engine.begin() as conn:
                    await queue.release(conn, rest)
                released += len(rest)
                break
            if await _load_chunk(rt, fs, tenant, chunk) == "pause":
                rest = [m["id"] for c in chunks[i + 1:] for m in c]
                async with rt.engine.begin() as conn:
                    await queue.release(conn, rest)
                released += len(rest) + len(chunk)
                break
    metrics.set_pause(DOMAIN, None)
    return len(msgs) - released  # messages finished (loaded, dead-lettered or acknowledged as duplicates)


async def drain(rt: Runtime, fs: FinSightClient, max_rounds: int = 1000) -> int:
    total = 0
    for _ in range(max_rounds):
        n = await run_once(rt, fs)
        if n == 0:
            break
        total += n
    return total
