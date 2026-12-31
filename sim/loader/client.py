"""FinSight API client used by the Loader: OAuth token cache plus the retry rules for each error.

What `FinSightClient.post_batch` does for each FinSight response:

| FinSight response                      | What we do                                     | Code             |
|----------------------------------------|------------------------------------------------|------------------|
| 429 RATE_LIMITED                       | wait Retry-After (or backoff), up to 5 waits,  | ERR-LOAD-001     |
|                                        | then pause                                     |                  |
| 503 SERVICE_UNAVAILABLE                | wait 60 s, up to 5 tries, then open the        | ERR-LOAD-002     |
|                                        | tenant circuit and pause                       |                  |
| 500 INTERNAL_ERROR                     | backoff from 2 s, up to 3 tries, then          | ERR-LOAD-015     |
|                                        | dead-letter                                    |                  |
| 504 GATEWAY_TIMEOUT                    | ask FinSight whether the batch arrived anyway; | ERR-LOAD-016     |
|                                        | if not, wait 30 s and retry once, then         |                  |
|                                        | dead-letter                                    |                  |
| 409 CONCURRENT_MODIFICATION            | wait 5 s, up to 3 tries, then dead-letter      | ERR-LOAD-013     |
| 401 TOKEN_EXPIRED                      | refresh the token once and retry               | ERR-LOAD-005     |
| 401 INVALID_TOKEN                      | drop the cached token, alert security, pause   | ERR-LOAD-006     |
|                                        | (no retry)                                     |                  |
| 403 INSUFFICIENT_SCOPE / TENANT_LOCKED | open the tenant circuit and pause the tenant   | ERR-LOAD-007/008 |
| 400 / 404 / 409 DUPLICATE_ENTRY / 422  | dead-letter, no retry                          | ERR-LOAD-0xx     |
| connection or read timeout             | backoff, up to 5 tries, then dead-letter       | ERR-LOAD-017     |

"Pause" means the messages go back to the queue untouched; "dead-letter" means they go to dlq.gl.v1.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

from sim.common import metrics
from sim.common.errors import FINSIGHT_CODE_TO_ERR
from sim.common.reference_data import all_tenants
from sim.common.runtime import Runtime

SCOPES = "finsight.gl.write finsight.batches.read"

# FinSight error codes that we retry; every other error is logged as a plain failure.
_RETRIED_CODES = (
    "RATE_LIMITED", "SERVICE_UNAVAILABLE", "INTERNAL_ERROR",
    "GATEWAY_TIMEOUT", "CONCURRENT_MODIFICATION", "TOKEN_EXPIRED",
)


class LoaderPause(Exception):
    """FinSight cannot take data right now (for example the token endpoint is down).

    `code` is an ERR-LOAD-* error code.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass
class Outcome:
    """Result of one `post_batch` call, including the retries it took."""

    kind: str  # "ok", "dlq" or "pause"
    error_code: Optional[str] = None
    message: str = ""
    status: Optional[int] = None
    body: Any = None
    attempts: int = 0
    timeline: list = field(default_factory=list)  # (status or "transport", error) per failed attempt


class TokenManager:
    """Client-credentials token cache. The token is renewed once 80% of its lifetime has passed."""

    def __init__(self, runtime: Runtime, http: httpx.AsyncClient, scopes: str = SCOPES) -> None:
        self.runtime = runtime
        self.http = http
        self.scopes = scopes
        self.access_token: Optional[str] = None
        self.refresh_token: Optional[str] = None
        self.obtained_at = 0.0
        self.lifetime_seconds = 0.0

    def _update_expiry_gauge(self) -> None:
        if self.access_token:
            seconds_left = max(0.0, self.obtained_at + self.lifetime_seconds - time.time())
        else:
            seconds_left = 0.0
        for tenant in all_tenants(self.runtime.settings.environment):
            metrics.finsight_token_expiry.labels(tenant).set(seconds_left)

    async def get(self) -> str:
        """Return a valid access token, fetching a new one if needed. Raises LoaderPause on failure."""
        renew_at = self.obtained_at + 0.8 * self.lifetime_seconds
        if self.access_token and time.time() < renew_at:
            self._update_expiry_gauge()
            return self.access_token
        await self.refresh()
        return self.access_token  # type: ignore[return-value]

    def invalidate(self) -> None:
        self.access_token = None
        self.refresh_token = None

    async def refresh(self) -> None:
        """Get a new token: try the refresh token first, then fall back to client credentials.

        Raises LoaderPause with ERR-LOAD-022 if the token endpoint is unreachable or returns 5xx,
        and ERR-LOAD-021 for any other non-200 answer.
        """
        settings = self.runtime.settings
        if self.refresh_token:
            form = {"grant_type": "refresh_token", "refresh_token": self.refresh_token}
            resp = await self._request_token(form)
            if resp is not None and resp.status_code == 200:
                return self._store(resp.json())
        form = {"grant_type": "client_credentials", "scope": self.scopes}
        credentials = (settings.finsight_client_id, settings.finsight_client_secret)
        resp = await self._request_token(form, auth=credentials)
        if resp is None or resp.status_code >= 500:
            raise LoaderPause("ERR-LOAD-022", "token endpoint unavailable")
        if resp.status_code != 200:
            message = f"token endpoint returned {resp.status_code}: {resp.text[:200]}"
            raise LoaderPause("ERR-LOAD-021", message)
        self._store(resp.json())

    async def _request_token(self, form: dict, auth=None) -> Optional[httpx.Response]:
        """POST to the token endpoint. Returns None when the endpoint cannot be reached."""
        try:
            return await self.http.post("/oauth2/token", data=form, auth=auth)
        except (httpx.TimeoutException, httpx.TransportError):
            return None

    def _store(self, body: dict) -> None:
        self.access_token = body["access_token"]
        self.refresh_token = body.get("refresh_token")
        self.lifetime_seconds = float(body.get("expires_in", 3600))
        self.obtained_at = time.time()
        self._update_expiry_gauge()


class FinSightClient:
    """HTTP client for the FinSight batch APIs, with token handling and retries.

    `scopes` are the OAuth scopes requested for the token (default: journal entries only).
    """

    def __init__(self, runtime: Runtime, http: httpx.AsyncClient | None = None, scopes: str = SCOPES) -> None:
        settings = runtime.settings
        self.runtime = runtime
        self.http = http or httpx.AsyncClient(
            base_url=settings.finsight_base_url,
            timeout=httpx.Timeout(settings.finsight_read_timeout_seconds, connect=5.0),
        )
        self.tokens = TokenManager(runtime, self.http, scopes)

    async def close(self) -> None:
        await self.http.aclose()

    async def _headers(self, extra: dict | None = None) -> dict:
        return {"Authorization": f"Bearer {await self.tokens.get()}", **(extra or {})}

    def _observe(self, tenant: str, resp: Optional[httpx.Response], elapsed: float) -> None:
        """Record request count, latency and the rate-limit headers FinSight sends back."""
        metrics.requests_total.labels("finsight").inc()
        metrics.api_duration.labels("finsight").observe(elapsed)
        metrics.finsight_response_ms.labels(tenant).observe(elapsed * 1000)
        if resp is not None and "X-RateLimit-Limit" in resp.headers:
            metrics.finsight_rl_limit.labels(tenant).set(float(resp.headers["X-RateLimit-Limit"]))
            metrics.finsight_rl_remaining.labels(tenant).set(float(resp.headers["X-RateLimit-Remaining"]))

    async def batch_status(self, tenant: str, batch_id: str) -> Optional[dict]:
        """Return FinSight's status document for a batch, or None if FinSight does not know it."""
        path = f"/api/v2/tenants/{tenant}/batches/{batch_id}"
        resp = await self.http.get(path, headers=await self._headers())
        return resp.json() if resp.status_code == 200 else None

    async def batch_records(self, tenant: str, batch_id: str) -> list[dict]:
        """Return the per-record results of a batch, following pagination until the last page."""
        records: list[dict] = []
        cursor = None
        while True:
            params = {"limit": 1000, **({"cursor": cursor} if cursor else {})}
            resp = await self.http.get(f"/api/v2/tenants/{tenant}/batches/{batch_id}/records",
                                       params=params, headers=await self._headers())
            resp.raise_for_status()
            page = resp.json()
            records.extend(page["data"])
            if not page["pagination"]["hasMore"]:
                return records
            cursor = page["pagination"]["nextCursor"]

    async def _send(self, tenant: str, path: str, body: bytes,
                    headers: dict) -> tuple[Optional[httpx.Response], Optional[str]]:
        """POST once. Returns (response, None), or (None, exception name) when the connection failed."""
        started = time.perf_counter()
        transport_error = None
        try:
            resp: Optional[httpx.Response] = await self.http.post(path, content=body, headers=headers)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            resp = None
            transport_error = type(exc).__name__
        self._observe(tenant, resp, time.perf_counter() - started)
        return resp, transport_error

    async def post_batch(self, tenant: str, body: bytes, idempotency_key: str, batch_id: str,
                         correlation_id: str, resource: str = "journal-entries") -> Outcome:
        """Send one batch to FinSight (POST /{resource}:batch), retrying as described in the module docstring.

        Never raises for FinSight errors: the result is an Outcome with kind "ok", "dlq" or "pause".
        """
        runtime = self.runtime
        waiter = runtime.waiter
        breaker = runtime.breaker(f"cb-finsight-{tenant}")
        retries = {
            "transport": 0, "rate_limited": 0, "unavailable": 0,
            "internal_error": 0, "gateway_timeout": 0, "concurrent_modification": 0,
        }
        token_refreshed = False
        attempts = 0
        timeline: list = []
        path = f"/api/v2/tenants/{tenant}/{resource}:batch"

        def finish(kind: str, error_code: Optional[str] = None, message: str = "",
                   status: Optional[int] = None, response_body: Any = None) -> Outcome:
            # Every result carries the attempt count and timeline as they are at the moment of returning.
            return Outcome(kind, error_code, message, status, response_body,
                           attempts=attempts, timeline=timeline)

        while True:
            if not breaker.allow():
                return finish("pause", "ERR-LOAD-002", f"circuit {breaker.name} open ({breaker.reason})")
            attempts += 1
            try:
                headers = await self._headers({
                    "Idempotency-Key": idempotency_key,
                    "X-Correlation-ID": correlation_id,
                    "X-Batch-ID": batch_id,
                    "X-Source-System": "S4H-MER-" + runtime.settings.environment,
                    "Content-Type": "application/json",
                })
            except LoaderPause as exc:
                return finish("pause", exc.code, str(exc))
            resp, transport_error = await self._send(tenant, path, body, headers)

            if resp is None:
                breaker.record_failure("transport")
                retries["transport"] += 1
                timeline.append(("transport", transport_error))
                if retries["transport"] >= 5:
                    return finish("dlq", "ERR-LOAD-017", f"connection failed 5 times ({transport_error})")
                await waiter.sleep(waiter.backoff(retries["transport"]))
                continue

            status = resp.status_code
            if status in (200, 202):
                breaker.record_success()
                return finish("ok", status=status, response_body=resp.json())
            try:
                code = resp.json()["error"]["code"]
            except Exception:
                code = "INTERNAL_ERROR" if status >= 500 else "INVALID_REQUEST"
            error_code = FINSIGHT_CODE_TO_ERR.get(code, "ERR-LOAD-009")
            timeline.append((status, code))
            event = "load.request.retry" if code in _RETRIED_CODES else "load.request.failed"
            runtime.log.warn(event, f"FinSight HTTP {status} {code} (attempt {attempts})",
                             correlation_id=correlation_id, batch_id=batch_id, error_code=error_code,
                             tenant=tenant)

            if code == "TOKEN_EXPIRED":
                if token_refreshed:
                    return finish("dlq", error_code, "token refresh did not help", status)
                token_refreshed = True
                try:
                    await self.tokens.refresh()
                except LoaderPause as exc:
                    return finish("pause", exc.code, str(exc))
                continue
            if code == "INVALID_TOKEN":
                self.tokens.invalidate()
                # No automatic retry for this tenant; the next token is fetched from scratch.
                breaker.force_open(code)
                runtime.log.error("load.security.alert",
                                  "INVALID_TOKEN from FinSight: cached token dropped, security team alerted",
                                  correlation_id=correlation_id, batch_id=batch_id, error_code=error_code)
                return finish("pause", error_code, "invalid token", status)
            if code in ("INSUFFICIENT_SCOPE", "TENANT_LOCKED"):
                breaker.force_open(code)
                return finish("pause", error_code, f"{code}: tenant {tenant} paused", status)
            if code == "RATE_LIMITED":
                retries["rate_limited"] += 1
                if retries["rate_limited"] > 5:
                    return finish("pause", error_code, "still rate limited after 5 waits", status)
                retry_after = resp.headers.get("Retry-After")
                if retry_after:
                    await waiter.sleep(float(retry_after))
                else:
                    await waiter.sleep(waiter.backoff(retries["rate_limited"]))
                continue
            if code == "SERVICE_UNAVAILABLE":
                breaker.record_failure(code)
                retries["unavailable"] += 1
                if retries["unavailable"] >= 5:
                    breaker.force_open(code)
                    return finish("pause", error_code, "503 after 5 linear retries; circuit opened", status)
                await waiter.sleep(60)
                continue
            if code == "INTERNAL_ERROR":
                breaker.record_failure(code)
                retries["internal_error"] += 1
                if retries["internal_error"] >= 3:
                    return finish("dlq", error_code, "500 after 3 attempts", status)
                await waiter.sleep(waiter.backoff(retries["internal_error"], base=2.0))
                continue
            if code == "GATEWAY_TIMEOUT":
                retries["gateway_timeout"] += 1
                # The request may have reached FinSight before the gateway gave up.
                existing = await self.batch_status(tenant, batch_id)
                if existing is not None:
                    breaker.record_success()
                    recovered = {"batchId": batch_id, "finsightBatchId": existing["finsightBatchId"],
                                 "recoveredAfterTimeout": True}
                    return finish("ok", status=202, response_body=recovered)
                if retries["gateway_timeout"] >= 2:
                    return finish("dlq", error_code, "504 twice; timeout flag set", status)
                await waiter.sleep(30)
                continue
            if code == "CONCURRENT_MODIFICATION":
                retries["concurrent_modification"] += 1
                if retries["concurrent_modification"] >= 3:
                    return finish("dlq", error_code, "concurrent modification persisted", status)
                await waiter.sleep(5)
                continue
            # 400 INVALID_REQUEST / INVALID_DATE_FORMAT / INVALID_CURRENCY_CODE, 404, 409 DUPLICATE_ENTRY, 422
            message = f"{status} {code}: {resp.text[:500]}"
            return finish("dlq", error_code, message, status, response_body=resp.json())
