"""SAP Extraction Agent for SRC-001 (General Ledger, ODP delta).

One run: check the client's time windows -> read the committed delta token -> pull every OData page
(at most `sap_max_connections` concurrent SAP sessions) -> verify the row count -> publish one message
per document to sap.raw.gl.v1 and register the batch -> keep the new token as *pending*.
The token is committed by the Reconciliation Service only after the batch reconciles, so a failed or
broken run repeats the same delta (ODP repeat delta). Nothing is published if any page fails.
"""
from __future__ import annotations

import asyncio
import re
import time
import uuid
from datetime import datetime

import httpx
from sqlalchemy import select, text, update

from sim.common import metrics, queue
from sim.common.errors import error_class
from sim.common.guardrails import extraction_block_reason, to_ist, utcnow
from sim.common.models import batch_runs, delta_tokens
from sim.common.reference_data import DOMAIN, PROVIDER_GL, TOPIC_RAW
from sim.common.runtime import Runtime

SERVICE = "sap-extraction-agent"
GL_PATH = "/sap/opu/odata/sap/ZFI_GL_JOURNALENTRY_ODP_SRV/FactsOfJournalEntryItem"
RECON_PATH = "/sap/opu/odata/sap/ZFI_GL_RECON_SRV/DocumentTotals"
_SKIP = re.compile(r"\$skiptoken='([^']+)'")
_DELTA = re.compile(r"!deltatoken='([^']+)'")


class SapError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class SapClient:
    """OData client with the D4 policy: timeout -> exponential backoff (3 tries, same $skiptoken);
    5xx -> linear 60 s (5 tries) then open cb-sap-odata; 401/403 -> stop (ERR-EXT-007)."""

    def __init__(self, rt: Runtime, http: httpx.AsyncClient | None = None) -> None:
        s = rt.settings
        self.rt = rt
        self.http = http or httpx.AsyncClient(
            base_url=s.sap_base_url, auth=(s.sap_user, s.sap_password),
            headers={"sap-client": s.sap_client, "Accept": "application/json"},
            timeout=httpx.Timeout(s.sap_read_timeout_seconds, connect=5.0),
        )
        self.sem = asyncio.Semaphore(min(s.sap_max_connections, 50))
        self.in_use = 0

    async def get(self, path: str, params: dict, correlation_id: str) -> dict:
        rt = self.rt
        cb = rt.breaker("cb-sap-odata")
        n_timeout = n_5xx = 0
        while True:
            if not cb.allow():
                raise SapError("ERR-EXT-006", "circuit cb-sap-odata is open")
            async with self.sem:
                self.in_use += 1
                metrics.sap_connections_in_use.set(self.in_use)
                metrics.sap_pool_utilisation.set(self.in_use / rt.settings.sap_max_connections)
                t0 = time.perf_counter()
                try:
                    metrics.requests_total.labels("sap").inc()
                    resp = await self.http.get(path, params=params, headers={"X-Correlation-ID": correlation_id})
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    resp = None
                    err = exc
                finally:
                    self.in_use -= 1
                    metrics.sap_connections_in_use.set(self.in_use)
                    elapsed = time.perf_counter() - t0
                    metrics.sap_response_ms.observe(elapsed * 1000)
                    metrics.api_duration.labels("sap").observe(elapsed)
            if resp is None:
                cb.record_failure("timeout")
                n_timeout += 1
                rt.log.warn("extract.package.retry", f"SAP call failed: {type(err).__name__}",
                            correlation_id=correlation_id, error_code="ERR-EXT-005")
                if n_timeout >= 3:
                    raise SapError("ERR-EXT-005", f"OData package read failed 3 times: {type(err).__name__}")
                await rt.waiter.sleep(rt.waiter.backoff(n_timeout))
                continue
            if resp.status_code == 200:
                cb.record_success()
                return resp.json()
            if resp.status_code in (401, 403):
                raise SapError("ERR-EXT-007", f"HTTP {resp.status_code} for technical user")
            if resp.status_code == 400:
                raise SapError("ERR-EXT-011", f"SAP rejected the request: {resp.text[:200]}")
            cb.record_failure(f"http_{resp.status_code}")
            n_5xx += 1
            rt.log.warn("extract.package.retry", f"SAP HTTP {resp.status_code}", correlation_id=correlation_id,
                        error_code="ERR-EXT-006")
            if n_5xx >= 5:
                cb.force_open(f"http_{resp.status_code}")
                raise SapError("ERR-EXT-006", f"HTTP {resp.status_code} after 5 attempts; circuit opened")
            await rt.waiter.sleep(60)

    async def close(self) -> None:
        await self.http.aclose()


async def _token_row(conn) -> dict:
    row = (await conn.execute(
        select(delta_tokens).where(delta_tokens.c.provider == PROVIDER_GL).with_for_update()
    )).mappings().first()
    if row is None:
        await conn.execute(delta_tokens.insert().values(provider=PROVIDER_GL, domain=DOMAIN))
        row = (await conn.execute(select(delta_tokens).where(delta_tokens.c.provider == PROVIDER_GL))).mappings().first()
    return dict(row)


async def _new_batch_id(conn, now: datetime) -> str:
    seq = int((await conn.execute(text("SELECT nextval('extract_batch_seq')"))).scalar_one())
    return f"BATCH-GL-{to_ist(now):%Y%m%d%H%M}-{seq % 500:03d}"  # 000-499; the Loader uses 500-999


async def run_once(rt: Runtime, sap: SapClient, now: datetime | None = None) -> dict:
    now = now or utcnow()
    s = rt.settings
    async with rt.engine.begin() as conn:
        tok = await _token_row(conn)
        reason = extraction_block_reason(now, tok["last_run_at"], s.extract_interval_minutes)
        metrics.set_pause(DOMAIN, reason if reason in ("batch_window", "sap_maintenance") else None)
        if reason:
            return {"status": "SKIPPED", "reason": reason}
        if tok["pending_batch_id"]:
            return {"status": "SKIPPED", "reason": "batch_in_flight", "batch_id": tok["pending_batch_id"]}
        await conn.execute(update(delta_tokens).where(delta_tokens.c.provider == PROVIDER_GL).values(last_run_at=now))

    corr = str(uuid.uuid4())
    started = utcnow()
    t0 = time.perf_counter()
    from_token = tok["committed_token"]
    base = {"$top": s.sap_package_size, "$inlinecount": "allpages", "$format": "json"}
    params = {**base, "!deltatoken": f"'{from_token}'"} if from_token else {**base, "$filter": "RLDNR eq '0L'"}
    rows: list[dict] = []
    expected = None
    pages = 0
    try:
        while True:
            d = (await sap.get(GL_PATH, params, corr))["d"]
            pages += 1
            if expected is None and "__count" in d:
                expected = int(d["__count"])
            rows.extend(d["results"])
            if d.get("__next"):
                params = {**base, "$skiptoken": f"'{_SKIP.search(d['__next']).group(1)}'"}
                continue
            new_token = _DELTA.search(d["__delta"]).group(1)
            break
        if expected is not None and len(rows) != expected:
            raise SapError("ERR-EXT-010", f"package integrity: received {len(rows)} rows, $inlinecount {expected}")
    except SapError as exc:
        metrics.last_run_status.labels(DOMAIN, "ALL").set(0)
        rt.log.error("extract.run.failed", f"{exc}; nothing published, delta token unchanged",
                     correlation_id=corr, error_code=exc.code, record_count=len(rows),
                     duration_ms=int((time.perf_counter() - t0) * 1000))
        metrics.errors_total.labels(DOMAIN, "ALL", error_class(exc.code), exc.code).inc()
        return {"status": "FAILED", "error_code": exc.code, "pages": pages}

    # Keep the newest version of each line (DQ-029), then group lines into documents
    latest: dict[tuple, dict] = {}
    for r in rows:
        r = {k: v for k, v in r.items() if k != "__metadata"}
        key = (r["RBUKRS"], r["GJAHR"], r["BELNR"], r["DOCLN"])
        if key not in latest or int(r["ZZ_CHANGE_SEQ"]) > int(latest[key]["ZZ_CHANGE_SEQ"]):
            latest[key] = r
    if len(latest) < len(rows):
        rt.log.info("extract.delta.deduplicated", f"{len(rows) - len(latest)} superseded line versions dropped",
                    correlation_id=corr, error_code="ERR-MAP-019")
    docs: dict[tuple, list[dict]] = {}
    for r in sorted(latest.values(), key=lambda x: (int(x["ZZ_CHANGE_SEQ"]), x["DOCLN"])):
        docs.setdefault((r["RBUKRS"], r["GJAHR"], r["BELNR"]), []).append(r)

    if not docs:
        async with rt.engine.begin() as conn:
            await conn.execute(update(delta_tokens).where(delta_tokens.c.provider == PROVIDER_GL)
                               .values(committed_token=new_token, last_success_at=utcnow()))
        metrics.last_run_status.labels(DOMAIN, "ALL").set(1)
        rt.log.info("extract.run.empty", "no changes in delta", correlation_id=corr, record_count=0,
                    duration_ms=int((time.perf_counter() - t0) * 1000))
        return {"status": "EMPTY", "token": new_token}

    extracted_at = utcnow().isoformat().replace("+00:00", "Z")
    async with rt.engine.begin() as conn:
        batch_id = await _new_batch_id(conn, now)
        for (bukrs, gjahr, belnr), lines in docs.items():
            doc_key = f"{bukrs}-{gjahr}-{belnr.lstrip('0') or '0'}"
            await queue.publish(conn, TOPIC_RAW, f"{bukrs}|{doc_key}", {
                "documentKey": doc_key, "companyCode": bukrs,
                "changeSeq": max(int(ln["ZZ_CHANGE_SEQ"]) for ln in lines),
                "extractedAt": extracted_at, "sourceEndpoint": "SRC-001", "provider": PROVIDER_GL, "lines": lines,
            }, batch_id, corr)
        await conn.execute(batch_runs.insert().values(
            batch_id=batch_id, domain=DOMAIN, provider=PROVIDER_GL, correlation_id=corr, status="EXTRACTED",
            from_token=from_token, to_token=new_token, docs_extracted=len(docs), lines_extracted=len(latest),
            extract_started_at=started, extract_finished_at=utcnow()))
        await conn.execute(update(delta_tokens).where(delta_tokens.c.provider == PROVIDER_GL)
                           .values(pending_token=new_token, pending_batch_id=batch_id))

    per_cc: dict[str, int] = {}
    for (bukrs, _, _), lines in docs.items():
        per_cc[bukrs] = per_cc.get(bukrs, 0) + len(lines)
    for cc, n in per_cc.items():
        metrics.records_processed.labels(DOMAIN, cc, "extract").inc(n)
        metrics.last_run_status.labels(DOMAIN, cc).set(1)
    rt.log.info("extract.batch.published", f"{len(docs)} documents from {pages} OData page(s), token {from_token} -> {new_token}",
                correlation_id=corr, batch_id=batch_id, record_count=len(latest),
                duration_ms=int((time.perf_counter() - t0) * 1000))
    return {"status": "EXTRACTED", "batch_id": batch_id, "documents": len(docs), "lines": len(latest),
            "pages": pages, "from_token": from_token, "to_token": new_token}
