"""SAP Extraction Agent for the General Ledger (SAP source SRC-001, ODP delta).

One run checks the time windows and the GL's schedule slot (Tier 1, HH:00 and HH:30 IST), reads the
committed delta token, downloads every OData page
(at most `sap_max_connections` SAP sessions at once), checks the row count, publishes one message
per document to sap.raw.gl.v1, registers the batch and stores the new delta token as *pending*.

The Reconciliation Service commits the token only after the batch reconciles, so a failed or broken
run reads the same delta again next time (ODP repeat delta). Nothing is published if any page fails.
"""
from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime

import httpx
from sqlalchemy import select, text, update

from sim.common import metrics, queue
from sim.common.errors import error_class
from sim.common.time_windows import extraction_block_reason, to_ist, utcnow
from sim.common.models import batch_runs, delta_tokens
from sim.common.reference_data import DOMAIN, GL_SCHEDULE, PLANNED_PAUSES, PROVIDER_GL, TOPIC_RAW
from sim.common.runtime import Runtime

SERVICE = "sap-extraction-agent"
GL_PATH = "/sap/opu/odata/sap/ZFI_GL_JOURNALENTRY_ODP_SRV/FactsOfJournalEntryItem"
RECON_PATH = "/sap/opu/odata/sap/ZFI_GL_RECON_SRV/DocumentTotals"
_SKIP_TOKEN = re.compile(r"\$skiptoken='([^']+)'")
_DELTA_TOKEN = re.compile(r"!deltatoken='([^']+)'")

_MAX_TIMEOUT_ATTEMPTS = 3
_MAX_SERVER_ERROR_ATTEMPTS = 5
_SERVER_ERROR_WAIT_SECONDS = 60


class SapError(Exception):
    """An SAP call failed for good. `code` is one of the ERR-EXT-* codes."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class SapClient:
    """OData client for SAP with the agreed retry policy.

    - Timeout or network error: retry with exponential backoff, 3 attempts in total, same $skiptoken
      (ERR-EXT-005).
    - HTTP 5xx: retry every 60 s, 5 attempts in total, then open the cb-sap-odata circuit (ERR-EXT-006).
    - HTTP 401/403: stop at once, the technical user is not allowed (ERR-EXT-007).
    - HTTP 400: stop at once, SAP rejected the request (ERR-EXT-011).
    """

    def __init__(self, runtime: Runtime, http: httpx.AsyncClient | None = None) -> None:
        settings = runtime.settings
        self.runtime = runtime
        self.http = http or httpx.AsyncClient(
            base_url=settings.sap_base_url,
            auth=(settings.sap_user, settings.sap_password),
            headers={"sap-client": settings.sap_client, "Accept": "application/json"},
            timeout=httpx.Timeout(settings.sap_read_timeout_seconds, connect=5.0),
        )
        self.semaphore = asyncio.Semaphore(min(settings.sap_max_connections, 50))
        self.in_use = 0

    async def _send(self, path: str, params: dict, correlation_id: str) -> httpx.Response:
        """One HTTP GET inside the connection limit, with the connection and latency metrics."""
        async with self.semaphore:
            self.in_use += 1
            metrics.sap_connections_in_use.set(self.in_use)
            metrics.sap_pool_utilisation.set(self.in_use / self.runtime.settings.sap_max_connections)
            started = time.perf_counter()
            try:
                metrics.requests_total.labels("sap").inc()
                return await self.http.get(path, params=params, headers={"X-Correlation-ID": correlation_id})
            finally:
                self.in_use -= 1
                metrics.sap_connections_in_use.set(self.in_use)
                elapsed = time.perf_counter() - started
                metrics.sap_response_ms.observe(elapsed * 1000)
                metrics.api_duration.labels("sap").observe(elapsed)

    async def get(self, path: str, params: dict, correlation_id: str) -> dict:
        """GET an OData resource and return the JSON body. Raises SapError when retries run out."""
        runtime = self.runtime
        breaker = runtime.breaker("cb-sap-odata")
        timeouts = 0
        server_errors = 0
        while True:
            if not breaker.allow():
                raise SapError("ERR-EXT-006", "circuit cb-sap-odata is open")
            try:
                response = await self._send(path, params, correlation_id)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                response = None
                error = exc

            if response is None:
                breaker.record_failure("timeout")
                timeouts += 1
                runtime.log.warn("extract.package.retry", f"SAP call failed: {type(error).__name__}",
                                 correlation_id=correlation_id, error_code="ERR-EXT-005")
                if timeouts >= _MAX_TIMEOUT_ATTEMPTS:
                    raise SapError("ERR-EXT-005", f"OData package read failed {_MAX_TIMEOUT_ATTEMPTS} times: "
                                                  f"{type(error).__name__}")
                await runtime.waiter.sleep(runtime.waiter.backoff(timeouts))
                continue

            status = response.status_code
            if status == 200:
                breaker.record_success()
                return response.json()
            if status in (401, 403):
                raise SapError("ERR-EXT-007", f"HTTP {status} for technical user")
            if status == 400:
                raise SapError("ERR-EXT-011", f"SAP rejected the request: {response.text[:200]}")

            breaker.record_failure(f"http_{status}")
            server_errors += 1
            runtime.log.warn("extract.package.retry", f"SAP HTTP {status}", correlation_id=correlation_id,
                             error_code="ERR-EXT-006")
            if server_errors >= _MAX_SERVER_ERROR_ATTEMPTS:
                breaker.force_open(f"http_{status}")
                raise SapError("ERR-EXT-006", f"HTTP {status} after {_MAX_SERVER_ERROR_ATTEMPTS} attempts; "
                                              "circuit opened")
            await runtime.waiter.sleep(_SERVER_ERROR_WAIT_SECONDS)

    async def close(self) -> None:
        await self.http.aclose()


@dataclass
class _Download:
    """What has been downloaded so far in one run (also reported when a page fails)."""

    rows: list[dict] = field(default_factory=list)
    pages: int = 0
    new_token: str | None = None


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


async def _token_row(conn) -> dict:
    """Lock and return the delta token row of the GL provider, creating it on the first run."""
    query = select(delta_tokens).where(delta_tokens.c.provider == PROVIDER_GL)
    row = (await conn.execute(query.with_for_update())).mappings().first()
    if row is None:
        await conn.execute(delta_tokens.insert().values(provider=PROVIDER_GL))
        row = (await conn.execute(query)).mappings().first()
    return dict(row)


async def _new_batch_id(conn, now: datetime) -> str:
    sequence = int((await conn.execute(text("SELECT nextval('extract_batch_seq')"))).scalar_one())
    # The extractor uses suffixes 000-499; the Loader uses 500-999
    return f"BATCH-GL-{to_ist(now):%Y%m%d%H%M}-{sequence % 500:03d}"


async def _claim_run(runtime: Runtime, now: datetime) -> tuple[dict, dict | None]:
    """Check the time windows and record this run's start time.

    Returns the token row and, if the run must be skipped, the result to return instead.
    """
    async with runtime.engine.begin() as conn:
        token_row = await _token_row(conn)
        interval = runtime.settings.extract_interval_minutes
        schedule = GL_SCHEDULE if runtime.settings.extract_schedule else None
        reason = extraction_block_reason(now, token_row["last_run_at"], interval, schedule)
        metrics.set_pause(DOMAIN, reason if reason in PLANNED_PAUSES else None)
        if reason:
            return token_row, {"status": "SKIPPED", "reason": reason}
        if token_row["pending_batch_id"]:
            pending_batch_id = token_row["pending_batch_id"]
            return token_row, {"status": "SKIPPED", "reason": "batch_in_flight", "batch_id": pending_batch_id}
        await conn.execute(
            update(delta_tokens).where(delta_tokens.c.provider == PROVIDER_GL).values(last_run_at=now)
        )
    return token_row, None


async def _download_pages(
    runtime: Runtime, sap: SapClient, from_token: str | None, correlation_id: str, download: _Download
) -> None:
    """Download every OData page of the delta into `download`.

    The first run (no token) starts an initial load of the leading ledger 0L. Raises SapError when a
    page fails or the row count does not match $inlinecount.
    """
    base_params = {"$top": runtime.settings.sap_package_size, "$inlinecount": "allpages", "$format": "json"}
    if from_token:
        params = {**base_params, "!deltatoken": f"'{from_token}'"}
    else:
        params = {**base_params, "$filter": "RLDNR eq '0L'"}
    expected_rows = None
    while True:
        page = (await sap.get(GL_PATH, params, correlation_id))["d"]
        download.pages += 1
        if expected_rows is None and "__count" in page:
            expected_rows = int(page["__count"])
        download.rows.extend(page["results"])
        if page.get("__next"):
            skip_token = _SKIP_TOKEN.search(page["__next"]).group(1)
            params = {**base_params, "$skiptoken": f"'{skip_token}'"}
            continue
        download.new_token = _DELTA_TOKEN.search(page["__delta"]).group(1)
        break
    received = len(download.rows)
    if expected_rows is not None and received != expected_rows:
        raise SapError("ERR-EXT-010",
                       f"package integrity: received {received} rows, $inlinecount {expected_rows}")


def _keep_latest_versions(runtime: Runtime, rows: list[dict], correlation_id: str) -> dict[tuple, dict]:
    """Keep only the newest version (highest ZZ_CHANGE_SEQ) of each line, without OData metadata.

    The same line can appear more than once in one delta when it changed several times (DQ-029).
    """
    latest: dict[tuple, dict] = {}
    for raw_row in rows:
        row = {key: value for key, value in raw_row.items() if key != "__metadata"}
        line_id = (row["RBUKRS"], row["GJAHR"], row["BELNR"], row["DOCLN"])
        if line_id not in latest or int(row["ZZ_CHANGE_SEQ"]) > int(latest[line_id]["ZZ_CHANGE_SEQ"]):
            latest[line_id] = row
    dropped = len(rows) - len(latest)
    if dropped > 0:
        runtime.log.info("extract.delta.deduplicated", f"{dropped} superseded line versions dropped",
                         correlation_id=correlation_id, error_code="ERR-MAP-019")
    return latest


def _group_by_document(lines: list[dict]) -> dict[tuple, list[dict]]:
    """Group lines by (company code, fiscal year, document number), in change order."""
    documents: dict[tuple, list[dict]] = {}
    for line in sorted(lines, key=lambda row: (int(row["ZZ_CHANGE_SEQ"]), row["DOCLN"])):
        documents.setdefault((line["RBUKRS"], line["GJAHR"], line["BELNR"]), []).append(line)
    return documents


async def _publish_batch(
    runtime: Runtime,
    now: datetime,
    documents: dict[tuple, list[dict]],
    line_count: int,
    from_token: str | None,
    new_token: str,
    correlation_id: str,
    started_at: datetime,
) -> str:
    """In one transaction: publish one message per document, register the batch and store the new
    token as pending. Returns the batch ID."""
    extracted_at = utcnow().isoformat().replace("+00:00", "Z")
    async with runtime.engine.begin() as conn:
        batch_id = await _new_batch_id(conn, now)
        for (company_code, fiscal_year, document_number), lines in documents.items():
            doc_key = f"{company_code}-{fiscal_year}-{document_number.lstrip('0') or '0'}"
            payload = {
                "documentKey": doc_key,
                "companyCode": company_code,
                "changeSeq": max(int(line["ZZ_CHANGE_SEQ"]) for line in lines),
                "extractedAt": extracted_at,
                "sourceEndpoint": "SRC-001",
                "provider": PROVIDER_GL,
                "lines": lines,
            }
            message_key = f"{company_code}|{doc_key}"
            await queue.publish(conn, TOPIC_RAW, message_key, payload, batch_id, correlation_id)
        await conn.execute(batch_runs.insert().values(
            batch_id=batch_id, domain=DOMAIN, provider=PROVIDER_GL, correlation_id=correlation_id,
            status="EXTRACTED", from_token=from_token, to_token=new_token, docs_extracted=len(documents),
            lines_extracted=line_count, extract_started_at=started_at, extract_finished_at=utcnow()))
        await conn.execute(update(delta_tokens).where(delta_tokens.c.provider == PROVIDER_GL)
                           .values(pending_token=new_token, pending_batch_id=batch_id))
    return batch_id


async def run_once(runtime: Runtime, sap: SapClient, now: datetime | None = None) -> dict:
    """Run one extraction. Returns a summary dict whose "status" is SKIPPED, FAILED, EMPTY or EXTRACTED."""
    now = now or utcnow()
    token_row, skipped = await _claim_run(runtime, now)
    if skipped:
        from sim.domains.extract import log_skip  # imported here to avoid an import cycle

        log_skip(runtime, "gl", PROVIDER_GL, skipped, GL_SCHEDULE, now)
        return skipped

    correlation_id = str(uuid.uuid4())
    started_at = utcnow()
    started = time.perf_counter()
    from_token = token_row["committed_token"]
    download = _Download()
    try:
        await _download_pages(runtime, sap, from_token, correlation_id, download)
    except SapError as exc:
        metrics.last_run_status.labels(DOMAIN, "ALL").set(0)
        runtime.log.error("extract.run.failed", f"{exc}; nothing published, delta token unchanged",
                          correlation_id=correlation_id, error_code=exc.code, record_count=len(download.rows),
                          duration_ms=_elapsed_ms(started))
        metrics.errors_total.labels(DOMAIN, "ALL", error_class(exc.code), exc.code).inc()
        return {"status": "FAILED", "error_code": exc.code, "pages": download.pages}
    new_token = download.new_token

    latest = _keep_latest_versions(runtime, download.rows, correlation_id)
    documents = _group_by_document(list(latest.values()))

    if not documents:
        # Nothing changed, so there is no batch to reconcile: commit the token straight away
        async with runtime.engine.begin() as conn:
            await conn.execute(update(delta_tokens).where(delta_tokens.c.provider == PROVIDER_GL)
                               .values(committed_token=new_token))
        metrics.last_run_status.labels(DOMAIN, "ALL").set(1)
        runtime.log.info("extract.run.empty", "no changes in delta", correlation_id=correlation_id,
                         record_count=0, duration_ms=_elapsed_ms(started))
        metrics.odp_last_delta_ts.labels(DOMAIN, PROVIDER_GL).set(time.time())
        return {"status": "EMPTY", "token": new_token}

    batch_id = await _publish_batch(runtime, now, documents, len(latest), from_token, new_token,
                                    correlation_id, started_at)

    lines_per_company: dict[str, int] = {}
    for (company_code, _, _), lines in documents.items():
        lines_per_company[company_code] = lines_per_company.get(company_code, 0) + len(lines)
    for company_code, line_count in lines_per_company.items():
        metrics.records_processed.labels(DOMAIN, company_code, "extract").inc(line_count)
        metrics.last_run_status.labels(DOMAIN, company_code).set(1)
    summary = (f"{len(documents)} documents from {download.pages} OData page(s), "
               f"token {from_token} -> {new_token}")
    runtime.log.info("extract.batch.published", summary,
                     correlation_id=correlation_id, batch_id=batch_id, record_count=len(latest),
                     duration_ms=_elapsed_ms(started))
    metrics.odp_last_delta_ts.labels(DOMAIN, PROVIDER_GL).set(time.time())
    return {"status": "EXTRACTED", "batch_id": batch_id, "documents": len(documents), "lines": len(latest),
            "pages": download.pages, "from_token": from_token, "to_token": new_token}
