"""FinSight API client for the Loader: OAuth token cache and the per-error-code retry policy of D4.

| FinSight response                | Policy (D4 / Appendix B)                                        | Code         |
|----------------------------------|-----------------------------------------------------------------|--------------|
| 429 RATE_LIMITED                 | wait Retry-After (else backoff), max 5, then pause              | ERR-LOAD-001 |
| 503 SERVICE_UNAVAILABLE          | linear 60 s x 5, then open the tenant circuit and pause         | ERR-LOAD-002 |
| 500 INTERNAL_ERROR               | backoff base 2 s, max 3 attempts, then DLQ                      | ERR-LOAD-015 |
| 504 GATEWAY_TIMEOUT              | check batch status (may have succeeded), retry once after 30 s, then DLQ | ERR-LOAD-016 |
| 409 CONCURRENT_MODIFICATION      | retry after 5 s, max 3, then DLQ                                | ERR-LOAD-013 |
| 401 TOKEN_EXPIRED                | refresh token once and retry                                    | ERR-LOAD-005 |
| 401 INVALID_TOKEN                | drop cached token, alert security, pause (no auto-retry)        | ERR-LOAD-006 |
| 403 INSUFFICIENT_SCOPE / TENANT_LOCKED | open the tenant circuit, pause the tenant                 | ERR-LOAD-007/008 |
| 400 / 404 / 409 DUPLICATE_ENTRY / 422 | DLQ, no retry                                              | ERR-LOAD-0xx |
| connect / read timeout           | backoff, max 5, then DLQ                                        | ERR-LOAD-017 |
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


class LoaderPause(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass
class Outcome:
    kind: str  # ok / dlq / pause
    error_code: Optional[str] = None
    message: str = ""
    status: Optional[int] = None
    body: Any = None
    attempts: int = 0
    timeline: list = field(default_factory=list)


class TokenManager:
    """Client-credentials token cache, refreshed at 80% of its lifetime (DESIGN_BASELINE)."""

    def __init__(self, rt: Runtime, http: httpx.AsyncClient) -> None:
        self.rt, self.http = rt, http
        self.access: Optional[str] = None
        self.refresh_token: Optional[str] = None
        self.obtained = 0.0
        self.ttl = 0.0

    def _expiry_gauge(self) -> None:
        left = max(0.0, self.obtained + self.ttl - time.time()) if self.access else 0.0
        for t in all_tenants(self.rt.settings.environment):
            metrics.finsight_token_expiry.labels(t).set(left)

    async def get(self) -> str:
        if self.access and time.time() < self.obtained + 0.8 * self.ttl:
            self._expiry_gauge()
            return self.access
        await self.refresh()
        return self.access  # type: ignore[return-value]

    def invalidate(self) -> None:
        self.access = None
        self.refresh_token = None

    async def refresh(self) -> None:
        s = self.rt.settings
        if self.refresh_token:
            data = {"grant_type": "refresh_token", "refresh_token": self.refresh_token}
            resp = await self._call(data)
            if resp is not None and resp.status_code == 200:
                return self._store(resp.json())
        data = {"grant_type": "client_credentials", "scope": SCOPES}
        resp = await self._call(data, auth=(s.finsight_client_id, s.finsight_client_secret))
        if resp is None or resp.status_code >= 500:
            raise LoaderPause("ERR-LOAD-022", "token endpoint unavailable")
        if resp.status_code != 200:
            raise LoaderPause("ERR-LOAD-021", f"token endpoint returned {resp.status_code}: {resp.text[:200]}")
        self._store(resp.json())

    async def _call(self, data: dict, auth=None) -> Optional[httpx.Response]:
        try:
            return await self.http.post("/oauth2/token", data=data, auth=auth)
        except (httpx.TimeoutException, httpx.TransportError):
            return None

    def _store(self, body: dict) -> None:
        self.access = body["access_token"]
        self.refresh_token = body.get("refresh_token")
        self.ttl = float(body.get("expires_in", 3600))
        self.obtained = time.time()
        self._expiry_gauge()


class FinSightClient:
    def __init__(self, rt: Runtime, http: httpx.AsyncClient | None = None) -> None:
        s = rt.settings
        self.rt = rt
        self.http = http or httpx.AsyncClient(
            base_url=s.finsight_base_url, timeout=httpx.Timeout(s.finsight_read_timeout_seconds, connect=5.0))
        self.tokens = TokenManager(rt, self.http)

    async def close(self) -> None:
        await self.http.aclose()

    async def _headers(self, extra: dict | None = None) -> dict:
        return {"Authorization": f"Bearer {await self.tokens.get()}", **(extra or {})}

    def _observe(self, tenant: str, resp: Optional[httpx.Response], elapsed: float) -> None:
        metrics.requests_total.labels("finsight").inc()
        metrics.api_duration.labels("finsight").observe(elapsed)
        metrics.finsight_response_ms.labels(tenant).observe(elapsed * 1000)
        if resp is not None and "X-RateLimit-Limit" in resp.headers:
            metrics.finsight_rl_limit.labels(tenant).set(float(resp.headers["X-RateLimit-Limit"]))
            metrics.finsight_rl_remaining.labels(tenant).set(float(resp.headers["X-RateLimit-Remaining"]))

    async def batch_status(self, tenant: str, batch_id: str) -> Optional[dict]:
        resp = await self.http.get(f"/api/v2/tenants/{tenant}/batches/{batch_id}", headers=await self._headers())
        return resp.json() if resp.status_code == 200 else None

    async def batch_records(self, tenant: str, batch_id: str) -> list[dict]:
        out, cursor = [], None
        while True:
            params = {"limit": 1000, **({"cursor": cursor} if cursor else {})}
            resp = await self.http.get(f"/api/v2/tenants/{tenant}/batches/{batch_id}/records",
                                       params=params, headers=await self._headers())
            resp.raise_for_status()
            page = resp.json()
            out.extend(page["data"])
            if not page["pagination"]["hasMore"]:
                return out
            cursor = page["pagination"]["nextCursor"]

    async def post_batch(self, tenant: str, body: bytes, idem_key: str, batch_id: str, correlation_id: str) -> Outcome:
        rt, w = self.rt, self.rt.waiter
        cb = rt.breaker(f"cb-finsight-{tenant}")
        n = {"conn": 0, "429": 0, "503": 0, "500": 0, "504": 0, "409": 0}
        refreshed = False
        attempts = 0
        timeline: list = []
        path = f"/api/v2/tenants/{tenant}/journal-entries:batch"
        while True:
            if not cb.allow():
                return Outcome("pause", "ERR-LOAD-002", f"circuit {cb.name} open ({cb.reason})", attempts=attempts,
                               timeline=timeline)
            attempts += 1
            try:
                headers = await self._headers({
                    "Idempotency-Key": idem_key, "X-Correlation-ID": correlation_id, "X-Batch-ID": batch_id,
                    "X-Source-System": "S4H-MER-" + rt.settings.environment, "Content-Type": "application/json"})
            except LoaderPause as exc:
                return Outcome("pause", exc.code, str(exc), attempts=attempts, timeline=timeline)
            t0 = time.perf_counter()
            try:
                resp: Optional[httpx.Response] = await self.http.post(path, content=body, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                resp = None
                err = type(exc).__name__
            self._observe(tenant, resp, time.perf_counter() - t0)

            if resp is None:
                cb.record_failure("transport")
                n["conn"] += 1
                timeline.append(("transport", err))
                if n["conn"] >= 5:
                    return Outcome("dlq", "ERR-LOAD-017", f"connection failed 5 times ({err})", attempts=attempts,
                                   timeline=timeline)
                await w.sleep(w.backoff(n["conn"]))
                continue

            status = resp.status_code
            if status in (200, 202):
                cb.record_success()
                return Outcome("ok", status=status, body=resp.json(), attempts=attempts, timeline=timeline)
            try:
                code = resp.json()["error"]["code"]
            except Exception:
                code = "INTERNAL_ERROR" if status >= 500 else "INVALID_REQUEST"
            err_code = FINSIGHT_CODE_TO_ERR.get(code, "ERR-LOAD-009")
            timeline.append((status, code))
            rt.log.warn("load.request.retry" if code in ("RATE_LIMITED", "SERVICE_UNAVAILABLE", "INTERNAL_ERROR",
                                                          "GATEWAY_TIMEOUT", "CONCURRENT_MODIFICATION", "TOKEN_EXPIRED")
                        else "load.request.failed",
                        f"FinSight HTTP {status} {code} (attempt {attempts})", correlation_id=correlation_id,
                        batch_id=batch_id, error_code=err_code, tenant=tenant)

            if code == "TOKEN_EXPIRED":
                if refreshed:
                    return Outcome("dlq", err_code, "token refresh did not help", status, attempts=attempts, timeline=timeline)
                refreshed = True
                try:
                    await self.tokens.refresh()
                except LoaderPause as exc:
                    return Outcome("pause", exc.code, str(exc), attempts=attempts, timeline=timeline)
                continue
            if code == "INVALID_TOKEN":
                self.tokens.invalidate()
                cb.force_open(code)  # no auto-retry for this tenant; the next token is fetched from scratch
                rt.log.error("load.security.alert", "INVALID_TOKEN from FinSight: cached token dropped, security team alerted",
                             correlation_id=correlation_id, batch_id=batch_id, error_code=err_code)
                return Outcome("pause", err_code, "invalid token", status, attempts=attempts, timeline=timeline)
            if code in ("INSUFFICIENT_SCOPE", "TENANT_LOCKED"):
                cb.force_open(code)
                return Outcome("pause", err_code, f"{code}: tenant {tenant} paused", status, attempts=attempts,
                               timeline=timeline)
            if code == "RATE_LIMITED":
                n["429"] += 1
                if n["429"] > 5:
                    return Outcome("pause", err_code, "still rate limited after 5 waits", status, attempts=attempts,
                                   timeline=timeline)
                retry_after = resp.headers.get("Retry-After")
                await w.sleep(float(retry_after) if retry_after else w.backoff(n["429"]))
                continue
            if code == "SERVICE_UNAVAILABLE":
                cb.record_failure(code)
                n["503"] += 1
                if n["503"] >= 5:
                    cb.force_open(code)
                    return Outcome("pause", err_code, "503 after 5 linear retries; circuit opened", status,
                                   attempts=attempts, timeline=timeline)
                await w.sleep(60)
                continue
            if code == "INTERNAL_ERROR":
                cb.record_failure(code)
                n["500"] += 1
                if n["500"] >= 3:
                    return Outcome("dlq", err_code, "500 after 3 attempts", status, attempts=attempts, timeline=timeline)
                await w.sleep(w.backoff(n["500"], base=2.0))
                continue
            if code == "GATEWAY_TIMEOUT":
                n["504"] += 1
                existing = await self.batch_status(tenant, batch_id)
                if existing is not None:
                    cb.record_success()
                    return Outcome("ok", status=202, body={"batchId": batch_id,
                                                           "finsightBatchId": existing["finsightBatchId"],
                                                           "recoveredAfterTimeout": True},
                                   attempts=attempts, timeline=timeline)
                if n["504"] >= 2:
                    return Outcome("dlq", err_code, "504 twice; timeout flag set", status, attempts=attempts,
                                   timeline=timeline)
                await w.sleep(30)
                continue
            if code == "CONCURRENT_MODIFICATION":
                n["409"] += 1
                if n["409"] >= 3:
                    return Outcome("dlq", err_code, "concurrent modification persisted", status, attempts=attempts,
                                   timeline=timeline)
                await w.sleep(5)
                continue
            # 400 INVALID_REQUEST / INVALID_DATE_FORMAT / INVALID_CURRENCY_CODE, 404, 409 DUPLICATE_ENTRY, 422
            return Outcome("dlq", err_code, f"{status} {code}: {resp.text[:500]}", status, body=resp.json(),
                           attempts=attempts, timeline=timeline)
