"""Extraction for SRC-002..SRC-012: same rules as the GL extraction agent (sim/extractor/worker.py).

One run per domain: check the time windows, the source's schedule slot (Tier 1/2 every 30 min at its own
minute offset, Tier 3 daily at 05:00 IST in the order PC -> CC -> FA -> budget) and the ODP interval, read
the committed delta token, download
every OData page through SapClient (same retries and circuit breaker), check the row count against
$inlinecount, keep the newest version of each record, group the records into units and publish one message
per unit to sap.raw.<domain>.v1, register the batch and store the new token as pending. The reconciler
commits the token. SRC-011 is a full extraction: it reads everything each run and has no delta token.
"""
from __future__ import annotations

import re
import time
import uuid
from datetime import datetime

from sqlalchemy import select, text, update

from sim.common import metrics, queue
from sim.common.errors import error_class
from sim.common.models import batch_runs, delta_tokens
from sim.common.reference_data import PLANNED_PAUSES
from sim.common.runtime import Runtime
from sim.common.time_windows import extraction_block_reason, to_ist, utcnow
from sim.domains.registry import DOMAINS, Domain
from sim.extractor.worker import SapClient, SapError

FULL_TOKEN = "FULL"  # stands in for a delta token for the full extraction (SRC-011)
_SKIP_TOKEN = re.compile(r"\$skiptoken='([^']+)'")
_DELTA_TOKEN = re.compile(r"!deltatoken='([^']+)'")


async def _token_row(conn, provider: str) -> dict:
    query = select(delta_tokens).where(delta_tokens.c.provider == provider)
    row = (await conn.execute(query.with_for_update())).mappings().first()
    if row is None:
        await conn.execute(delta_tokens.insert().values(provider=provider))
        row = (await conn.execute(query)).mappings().first()
    return dict(row)


async def _waiting_for(conn, before: Domain, slot_start: datetime) -> str | None:
    """Tier 3 order (PC -> CC -> FA -> budget): "waiting_for_<name>" until `before` ran in this slot and its
    batch is settled (reconciled or broken), otherwise None."""
    row = (await conn.execute(select(delta_tokens).where(delta_tokens.c.provider == before.provider))).mappings().first()
    if row is None or row["last_run_at"] is None or row["last_run_at"] < slot_start or row["pending_batch_id"]:
        return f"waiting_for_{before.name}"
    return None


async def _claim_run(runtime: Runtime, domain: Domain, now: datetime) -> tuple[dict, dict | None]:
    """Check the windows, the source's schedule slot and (Tier 3) whether the source before it has run today.
    Records the run. Returns the token row and, when skipped, the result."""
    settings = runtime.settings
    schedule = domain.schedule if settings.extract_schedule else None
    async with runtime.engine.begin() as conn:
        token_row = await _token_row(conn, domain.provider)
        reason = extraction_block_reason(now, token_row["last_run_at"], settings.extract_interval_minutes, schedule)
        metrics.set_pause(domain.name, reason if reason in PLANNED_PAUSES else None)
        if reason is None and schedule is not None and schedule.after:
            reason = await _waiting_for(conn, DOMAINS[schedule.after], schedule.slot_start(now))
        if reason:
            return token_row, {"status": "SKIPPED", "reason": reason}
        if token_row["pending_batch_id"]:
            return token_row, {"status": "SKIPPED", "reason": "batch_in_flight",
                               "batch_id": token_row["pending_batch_id"]}
        await conn.execute(update(delta_tokens).where(delta_tokens.c.provider == domain.provider)
                           .values(last_run_at=now))
    return token_row, None


async def download(runtime: Runtime, sap: SapClient, domain: Domain, from_token: str | None,
                   correlation_id: str) -> tuple[list[dict], int, str]:
    """Read every page. Returns (rows without __metadata, pages, new token). Raises SapError."""
    base = {"$top": runtime.settings.sap_package_size, "$inlinecount": "allpages", "$format": "json"}
    params = {**base, "!deltatoken": f"'{from_token}'"} if domain.delta and from_token else dict(base)
    rows: list[dict] = []
    pages = 0
    expected = None
    while True:
        page = (await sap.get(domain.path, params, correlation_id))["d"]
        pages += 1
        if expected is None and "__count" in page:
            expected = int(page["__count"])
        rows.extend({key: value for key, value in row.items() if key != "__metadata"} for row in page["results"])
        if page.get("__next"):
            params = {**base, "$skiptoken": f"'{_SKIP_TOKEN.search(page['__next']).group(1)}'"}
            continue
        break
    if expected is not None and len(rows) != expected:
        raise SapError("ERR-EXT-010", f"package integrity: received {len(rows)} rows, $inlinecount {expected}")
    if not domain.delta:
        return rows, pages, FULL_TOKEN
    return rows, pages, _DELTA_TOKEN.search(page["__delta"]).group(1)


def units(domain: Domain, rows: list[dict]) -> dict[str, list[dict]]:
    """Newest version of each record (rows come in change order, later wins), grouped into units."""
    latest: dict[str, dict] = {}
    for row in rows:
        latest.pop(domain.record_key(row), None)  # re-insert so the order follows the newest change
        latest[domain.record_key(row)] = row
    grouped: dict[str, list[dict]] = {}
    for row in latest.values():
        grouped.setdefault(domain.unit_of(row), []).append(row)
    return grouped


async def _new_batch_id(conn, domain: Domain, now: datetime) -> str:
    sequence = int((await conn.execute(text("SELECT nextval('extract_batch_seq')"))).scalar_one())
    return f"BATCH-{domain.prefix}-{to_ist(now):%Y%m%d%H%M}-{sequence % 500:03d}"


_last_skip: dict[str, tuple] = {}  # provider -> (reason, next run) last logged, so a waiting source logs once


def skip_message(reason: str, schedule, now: datetime, interval_minutes: float) -> str:
    """Readable reason why a source did not run now, with when it runs next."""
    if reason == "waiting_for_slot":
        return f"waiting for its next slot at {schedule.next_start(now):%H:%M} IST ({schedule.describe()})"
    if reason.startswith("waiting_for_"):
        return f"waiting until {reason.removeprefix('waiting_for_')} has run and reconciled today"
    return {
        "batch_window": "SAP batch window 01:00-04:30 IST",
        "catchup_grace": "catch-up starts at 04:45 IST",
        "sap_maintenance": "SAP maintenance window",
        "odp_min_interval": f"ODP minimum interval of {interval_minutes:g} min since the last pull",
        "batch_in_flight": "previous batch not reconciled yet",
    }.get(reason, reason)


def log_skip(runtime: Runtime, name: str, provider: str, skipped: dict, schedule, now: datetime) -> None:
    """Log why a source is skipped, once per change of reason or next run (the worker polls every 5 s)."""
    reason = skipped["reason"]
    message = skip_message(reason, schedule, now, runtime.settings.extract_interval_minutes)
    if _last_skip.get(provider) == (reason, message):
        return
    _last_skip[provider] = (reason, message)
    runtime.log.info("extract.run.waiting", f"{name}: not extracting now, {message}", domain=name)


def _log_skip(runtime: Runtime, domain: Domain, skipped: dict, now: datetime) -> None:
    log_skip(runtime, domain.name, domain.provider, skipped, domain.schedule, now)


async def run_once(runtime: Runtime, sap: SapClient, domain: Domain, now: datetime | None = None) -> dict:
    """Run one extraction of `domain`. Returns a summary with "status" SKIPPED, FAILED, EMPTY or EXTRACTED."""
    now = now or utcnow()
    token_row, skipped = await _claim_run(runtime, domain, now)
    if skipped:
        _log_skip(runtime, domain, skipped, now)
        return skipped
    correlation_id = str(uuid.uuid4())
    started_at, started = utcnow(), time.perf_counter()
    from_token = token_row["committed_token"] if domain.delta else None
    try:
        rows, pages, new_token = await download(runtime, sap, domain, from_token, correlation_id)
    except SapError as exc:
        metrics.errors_total.labels(domain.name, "ALL", error_class(exc.code), exc.code).inc()
        runtime.log.error("extract.run.failed", f"{domain.name}: {exc}; nothing published, delta token unchanged",
                          domain=domain.name, correlation_id=correlation_id, error_code=exc.code)
        return {"status": "FAILED", "error_code": exc.code}

    grouped = units(domain, rows)
    if not grouped:
        async with runtime.engine.begin() as conn:
            await conn.execute(update(delta_tokens).where(delta_tokens.c.provider == domain.provider)
                               .values(committed_token=new_token if domain.delta else None))
        metrics.odp_last_delta_ts.labels(domain.name, domain.provider).set(time.time())
        runtime.log.info("extract.run.empty", f"{domain.name}: no changes in SAP since token {from_token}",
                         domain=domain.name, correlation_id=correlation_id, record_count=0)
        return {"status": "EMPTY", "token": new_token}

    extracted_at = utcnow().isoformat().replace("+00:00", "Z")
    record_count = sum(len(records) for records in grouped.values())
    async with runtime.engine.begin() as conn:
        batch_id = await _new_batch_id(conn, domain, now)
        for unit, records in grouped.items():
            company_code = records[0][domain.company_field]
            payload = {"unitKey": unit, "companyCode": company_code, "extractedAt": extracted_at,
                       "sourceEndpoint": domain.source_id, "provider": domain.provider, "records": records}
            await queue.publish(conn, domain.topic_raw, f"{company_code}|{unit}"[:80], payload, batch_id,
                                correlation_id)
        await conn.execute(batch_runs.insert().values(
            batch_id=batch_id, domain=domain.name, provider=domain.provider, correlation_id=correlation_id,
            status="EXTRACTED", from_token=from_token, to_token=new_token, docs_extracted=len(grouped),
            lines_extracted=record_count, extract_started_at=started_at, extract_finished_at=utcnow()))
        await conn.execute(update(delta_tokens).where(delta_tokens.c.provider == domain.provider)
                           .values(pending_token=new_token, pending_batch_id=batch_id))

    per_company: dict[str, int] = {}
    for records in grouped.values():
        company_code = records[0][domain.company_field]
        per_company[company_code] = per_company.get(company_code, 0) + len(records)
    for company_code, count in per_company.items():
        metrics.records_processed.labels(domain.name, company_code, "extract").inc(count)
    runtime.log.info("extract.batch.published",
                     f"{domain.name}: {len(grouped)} units, {record_count} records from {pages} page(s), "
                     f"token {from_token} -> {new_token}",
                     domain=domain.name, correlation_id=correlation_id, batch_id=batch_id, record_count=record_count,
                     duration_ms=int((time.perf_counter() - started) * 1000))
    metrics.odp_last_delta_ts.labels(domain.name, domain.provider).set(time.time())
    return {"status": "EXTRACTED", "batch_id": batch_id, "units": len(grouped), "records": record_count,
            "pages": pages, "from_token": from_token, "to_token": new_token}
