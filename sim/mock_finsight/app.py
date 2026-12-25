"""Mock Zetheta FinSight 4.2 exposing DST-001 and its supporting endpoints.

Run:  uvicorn sim.mock_finsight.app:app --port 8002

Implements the contract in api/API_FinSight_Destination.yaml for journal entries:
- POST /oauth2/token (client_credentials and refresh_token grants, scopes);
- POST /api/v2/tenants/{tenantId}/journal-entries:batch with Idempotency-Key, X-RateLimit-* headers,
  Retry-After on 429, every Appendix B error code, document-level atomicity and JE-BALANCE;
- GET  /api/v2/tenants/{tenantId}/batches/{batchId} (SUP-02) and .../records (SUP-03).
Processing is synchronous: the batch is COMPLETED when the 202 is returned (production is asynchronous).
Simulation controls under /admin (fault injection, tenant lock, token expiry, tampering, control totals).
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
import uuid
from base64 import b64decode
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional

from fastapi import Depends, FastAPI, Form, Header, Query, Request
from fastapi.openapi.models import OAuthFlowClientCredentials, OAuthFlows
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2, HTTPBearer
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import and_, delete, func, select, text, update
from sqlalchemy.exc import IntegrityError

from sim.common.config import get_settings
from sim.common.db import make_engine, truncate_all
from sim.common.reference_data import COA, ISO_4217
from sim.contracts import JournalEntryBatchRequest
from sim.mock_finsight.models import (
    batch_requests, finsight_batches, journal_entries, metadata, oauth_tokens, record_keys, record_results,
)

API = "/api/v2/tenants/{tenant_id}"
ALL_SCOPES = {
    "finsight.gl.write", "finsight.ap.write", "finsight.ar.write", "finsight.masterdata.write",
    "finsight.procurement.write", "finsight.sales.write", "finsight.assets.write", "finsight.treasury.write",
    "finsight.planning.write", "finsight.inventory.write", "finsight.batches.read",
}
RETRYABLE = {"RATE_LIMITED", "INTERNAL_ERROR", "SERVICE_UNAVAILABLE", "GATEWAY_TIMEOUT",
             "CONCURRENT_MODIFICATION", "TOKEN_EXPIRED"}


class Faults:
    def __init__(self) -> None:
        self.mode: Optional[str] = None
        self.remaining = 0
        self.tenant: Optional[str] = None
        self.retry_after = 1

    def take(self, tenant: str) -> Optional[str]:
        if not self.mode or self.remaining <= 0 or (self.tenant and self.tenant != tenant):
            return None
        self.remaining -= 1
        mode = self.mode
        if self.remaining <= 0:
            self.mode = None
        return mode


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    app.state.engine = make_engine(s.finsight_db_url)
    _reset_state(app)
    yield
    await app.state.engine.dispose()


def _reset_state(app: FastAPI) -> None:
    s = get_settings()
    app.state.faults = Faults()
    app.state.locked = set()
    app.state.token_ttl = s.finsight_token_ttl_seconds
    app.state.rate_limit = s.finsight_rate_limit_per_minute
    app.state.windows = {}  # tenant -> [window_start_epoch_minute, count]


app = FastAPI(title="Mock Zetheta FinSight (DST-001)", lifespan=lifespan)

# Security schemes for the Swagger "Authorize" button. auto_error=False: the endpoints still check the token
# themselves in _authorise(), so they return the FinSight error codes (INVALID_TOKEN, TOKEN_EXPIRED, ...).
bearer_scheme = HTTPBearer(auto_error=False, scheme_name="bearerToken",
                           description="Paste an access_token from POST /oauth2/token")
oauth_scheme = OAuth2(
    flows=OAuthFlows(clientCredentials=OAuthFlowClientCredentials(
        tokenUrl="/oauth2/token",
        scopes={"finsight.gl.write": "load journal entries", "finsight.batches.read": "read batch status"})),
    scheme_name="finsightOAuth2", auto_error=False,
    description="Swagger gets the token itself: client_id mer-int-loader, client_secret from .env")
SECURED = [Depends(bearer_scheme), Depends(oauth_scheme)]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(t: datetime) -> str:
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def fs_error(status: int, code: str, message: str, request: Request, *, batch_id: str | None = None,
             details: list | None = None, headers: dict | None = None) -> JSONResponse:
    body = {"error": {
        "code": code, "httpStatus": status, "message": message, "retryable": code in RETRYABLE,
        "correlationId": request.headers.get("X-Correlation-ID") or str(uuid.uuid4()),
        "batchId": batch_id, "timestamp": iso(utcnow()), "details": details or [],
    }}
    h = {"X-Correlation-ID": body["error"]["correlationId"], **(headers or {})}
    if status == 401:
        h["WWW-Authenticate"] = f'Bearer error="{"invalid_token"}", error_description="{code}"'
    return JSONResponse(status_code=status, content=body, headers=h)


# ----------------------------------------------------------------------------- OAuth 2.0
def _token_response(row: dict) -> dict:
    return {"access_token": row["access_token"], "token_type": "Bearer",
            "expires_in": int((row["expires_at"] - utcnow()).total_seconds()),
            "scope": row["scopes"], "refresh_token": row["refresh_token"]}


@app.post("/oauth2/token")
async def token(
    request: Request,
    grant_type: str = Form(...),
    client_id: Optional[str] = Form(None),
    client_secret: Optional[str] = Form(None),
    scope: Optional[str] = Form(None),
    refresh_token: Optional[str] = Form(None),
    authorization: Optional[str] = Header(None),
):
    s = get_settings()
    if authorization and authorization.lower().startswith("basic "):
        client_id, _, client_secret = b64decode(authorization[6:]).decode().partition(":")
    engine = request.app.state.engine
    now = utcnow()
    if grant_type == "client_credentials":
        if client_id != s.finsight_client_id or not secrets.compare_digest(client_secret or "", s.finsight_client_secret):
            return JSONResponse(status_code=401, content={"error": "invalid_client",
                                                          "error_description": "Client authentication failed"})
        scopes = set((scope or "finsight.gl.write finsight.batches.read").split())
        if not scopes <= ALL_SCOPES:
            return JSONResponse(status_code=400, content={"error": "invalid_scope",
                                                          "error_description": f"unknown scopes {sorted(scopes - ALL_SCOPES)}"})
    elif grant_type == "refresh_token":
        async with engine.connect() as conn:
            old = (await conn.execute(select(oauth_tokens).where(oauth_tokens.c.refresh_token == (refresh_token or "")))).mappings().first()
        if not old or old["revoked"] or old["refresh_expires_at"] <= now:
            return JSONResponse(status_code=400, content={"error": "invalid_grant",
                                                          "error_description": "refresh token invalid or expired"})
        client_id, scopes = old["client_id"], set(old["scopes"].split())
        async with engine.begin() as conn:
            await conn.execute(update(oauth_tokens).where(oauth_tokens.c.access_token == old["access_token"])
                               .values(revoked=True))
    else:
        return JSONResponse(status_code=400, content={"error": "unsupported_grant_type"})

    row = {"access_token": secrets.token_hex(32), "refresh_token": secrets.token_hex(32), "client_id": client_id,
           "scopes": " ".join(sorted(scopes)), "expires_at": now + timedelta(seconds=request.app.state.token_ttl),
           "refresh_expires_at": now + timedelta(hours=24), "revoked": False}
    async with engine.begin() as conn:
        await conn.execute(oauth_tokens.insert().values(**row))
    return _token_response(row)


async def _authorise(request: Request, required_scope: str) -> Optional[JSONResponse]:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return fs_error(401, "INVALID_TOKEN", "Missing bearer token", request)
    async with request.app.state.engine.connect() as conn:
        tok = (await conn.execute(select(oauth_tokens).where(oauth_tokens.c.access_token == auth[7:]))).mappings().first()
    if tok is None or tok["revoked"]:
        return fs_error(401, "INVALID_TOKEN", "Token is malformed, revoked, or from wrong issuer", request)
    if tok["expires_at"] <= utcnow():
        return fs_error(401, "TOKEN_EXPIRED", "OAuth 2.0 access token has expired", request)
    if required_scope not in tok["scopes"].split():
        return fs_error(403, "INSUFFICIENT_SCOPE", f"Token lacks scope {required_scope}", request)
    return None


def _rate_limit(request: Request, tenant: str) -> tuple[bool, dict]:
    limit = request.app.state.rate_limit
    minute = int(time.time() // 60)
    win = request.app.state.windows.setdefault(tenant, [minute, 0])
    if win[0] != minute:
        win[0], win[1] = minute, 0
    allowed = win[1] < limit
    if allowed:
        win[1] += 1
    reset = (minute + 1) * 60
    headers = {"X-RateLimit-Limit": str(limit), "X-RateLimit-Remaining": str(max(0, limit - win[1])),
               "X-RateLimit-Reset": str(reset)}
    if not allowed:
        headers["Retry-After"] = str(max(1, int(reset - time.time())))
    return allowed, headers


# ----------------------------------------------------------------------------- DST-001
def _normalise(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _normalise(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalise(v) for v in value]
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def payload_hash(entry: dict) -> str:
    body = {k: v for k, v in entry.items() if k != "lineage"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _validation_error(exc: ValidationError, request: Request, batch_id: str | None) -> JSONResponse:
    details = [{"field": ".".join(str(p) for p in e["loc"]), "issue": e["msg"],
                "rejectedValue": None if e.get("input") is None else str(e.get("input"))[:100]}
               for e in exc.errors()[:50]]
    fields = " ".join(d["field"] for d in details)
    if "postingDate" in fields or "documentDate" in fields:
        code = "INVALID_DATE_FORMAT"
    elif "Currency" in fields:
        code = "INVALID_CURRENCY_CODE"
    else:
        code = "INVALID_REQUEST"
    return fs_error(400, code, "Request body fails JSON schema validation", request, batch_id=batch_id, details=details)


def _example_record(line: int, gl_account: str, dc: str, amount: float, cost_centre: str | None) -> dict:
    line_id = f"MC01-2026-900000001-{line:03d}"
    return {
        "idempotencyKey": hashlib.sha256(f"S4H|gl|{line_id}|1".encode()).hexdigest(),
        "changeType": "UPSERT",
        "journalEntry": {
            "tenantId": "TNT-MER-MC01-SBX", "companyCode": "MC01",
            "documentId": "MC01-2026-900000001", "lineItemId": line_id,
            "postingDate": "2026-12-22", "documentDate": "2026-12-22",
            "fiscalYear": "FY2026-27", "fiscalPeriod": 9, "isSpecialPeriod": False, "adjustmentPeriod": None,
            "calendarYear": 2026, "calendarMonth": 12, "documentType": "GENERAL_JOURNAL",
            "isReversal": False, "isReversed": False, "reversedDocumentId": None,
            "glAccount": gl_account, "accountClass": "EXPENSE" if gl_account == "620000" else "LIABILITY",
            "debitCreditIndicator": dc, "isNegativePosting": False,
            "amountLC": amount, "amountTC": amount, "amountGC": amount,
            "localCurrency": "INR", "transactionCurrency": "INR", "groupCurrency": "INR",
            "costCentre": cost_centre, "profitCentre": "101000", "segment": "MFG_AUTO", "tradingPartner": None,
            "taxComponent": None, "gst": None,
            "lineage": {
                "sapDocumentNumber": "0900000001", "companyCode": "MC01", "fiscalYear": "2026",
                "lineItem": f"{line:03d}", "extractionBatchId": "BATCH-GL-202612250900-001",
                "kafkaOffset": "manual.swagger:0:1", "transformVersion": "1.0.0", "finsightRecordId": None,
                "sourceEndpoint": "SRC-001", "sourceObject": "ACDOCA",
            },
        },
    }


# Example for Swagger "Try it out": one balanced document (power accrual 10,000.00), tenant TNT-MER-MC01-SBX
EXAMPLE_BATCH = {
    "batchId": "BATCH-GL-202612250900-900",
    "sourceSystem": "S4H-MER-DEV",
    "domain": "gl",
    "extractedAt": "2026-12-25T03:30:00Z",
    "recordCount": 2,
    "records": [
        _example_record(1, "620000", "DEBIT", 10000.00, "110100"),
        _example_record(2, "219000", "CREDIT", -10000.00, None),
    ],
}

BATCH_OPENAPI = {
    "requestBody": {
        "required": True,
        "description": "JournalEntryBatchRequest (api/API_FinSight_Destination.yaml, DST-001). Max 1,000 records. "
                       "The lines of a document must sum to 0.",
        "content": {"application/json": {
            "schema": {"type": "object", "required": ["batchId", "sourceSystem", "domain", "recordCount", "records"]},
            "example": EXAMPLE_BATCH,
        }},
    }
}


@app.post(API + "/journal-entries:batch", dependencies=SECURED, openapi_extra=BATCH_OPENAPI,
          summary="DST-001 Create journal entry lines in batch")
async def post_journal_entries(
    tenant_id: str,
    request: Request,
    idempotency_key: Optional[str] = Header(
        None, alias="Idempotency-Key",
        description="Required. Any unique string per call, e.g. demo-001. Same key + same body = stored answer "
                    "replayed; same key + different body = 409 DUPLICATE_ENTRY."),
    x_correlation_id: Optional[str] = Header(None, alias="X-Correlation-ID", description="Optional UUID for tracing"),
    x_batch_id: Optional[str] = Header(None, alias="X-Batch-ID", description="Optional, same as body batchId"),
    x_source_system: Optional[str] = Header(None, alias="X-Source-System", description="Optional, e.g. S4H-MER-DEV"),
):
    # The header parameters above only document the headers for Swagger; the checks below read request.headers.
    st = request.app.state
    denied = await _authorise(request, "finsight.gl.write")
    if denied:
        return denied
    if tenant_id in st.locked:
        return fs_error(403, "TENANT_LOCKED", f"Tenant {tenant_id} is locked", request)
    allowed, rl_headers = _rate_limit(request, tenant_id)
    if not allowed:
        return fs_error(429, "RATE_LIMITED", "Rate limit exceeded", request, headers=rl_headers)
    fault = st.faults.take(tenant_id)
    if fault == "429":
        return fs_error(429, "RATE_LIMITED", "Rate limit exceeded (injected)", request,
                        headers={**rl_headers, "Retry-After": str(st.faults.retry_after)})
    if fault == "500":
        return fs_error(500, "INTERNAL_ERROR", "Unexpected platform error (injected)", request, headers=rl_headers)
    if fault == "503":
        return fs_error(503, "SERVICE_UNAVAILABLE", "Platform under maintenance (injected)", request,
                        headers={**rl_headers, "Retry-After": "60"})
    if fault == "504":
        return fs_error(504, "GATEWAY_TIMEOUT", "Upstream service timeout (injected)", request, headers=rl_headers)
    if fault == "409":
        return fs_error(409, "CONCURRENT_MODIFICATION", "Another process is modifying the resource (injected)",
                        request, headers=rl_headers)

    idem = request.headers.get("Idempotency-Key")
    if not idem:
        return fs_error(400, "INVALID_REQUEST", "Idempotency-Key header is required", request, headers=rl_headers)
    raw = await request.body()
    req_hash = hashlib.sha256(raw).hexdigest()
    engine = st.engine
    async with engine.connect() as conn:
        prior = (await conn.execute(select(batch_requests).where(and_(
            batch_requests.c.tenant_id == tenant_id, batch_requests.c.idempotency_key == idem)))).mappings().first()
    if prior:
        if prior["request_hash"] == req_hash:
            body = {**prior["response"], "idempotentReplay": True}
            return JSONResponse(status_code=prior["status_code"], content=body,
                                headers={**rl_headers, "Idempotent-Replayed": "true"})
        return fs_error(409, "DUPLICATE_ENTRY", "Idempotency-Key reused with a different request body",
                        request, headers=rl_headers)

    try:
        parsed = json.loads(raw, parse_float=Decimal)
    except ValueError:
        return fs_error(400, "INVALID_REQUEST", "Body is not valid JSON", request, headers=rl_headers)
    try:
        batch = JournalEntryBatchRequest.model_validate(parsed)
    except ValidationError as exc:
        return _validation_error(exc, request, parsed.get("batchId") if isinstance(parsed, dict) else None)
    if batch.recordCount != len(batch.records):
        return fs_error(400, "INVALID_REQUEST", "recordCount does not equal the number of records", request,
                        batch_id=batch.batchId, headers=rl_headers)
    for i, rec in enumerate(batch.records):
        je = rec.journalEntry
        if je.tenantId != tenant_id:
            return fs_error(400, "INVALID_REQUEST", "tenantId in body differs from path (cross-tenant guard)",
                            request, batch_id=batch.batchId, headers=rl_headers,
                            details=[{"recordIndex": i, "field": "journalEntry.tenantId", "issue": "tenant mismatch"}])
        for f in ("localCurrency", "transactionCurrency", "groupCurrency"):
            if getattr(je, f) not in ISO_4217:
                return fs_error(400, "INVALID_CURRENCY_CODE", f"{f} is not a valid ISO 4217 code", request,
                                batch_id=batch.batchId, headers=rl_headers,
                                details=[{"recordIndex": i, "field": f"journalEntry.{f}", "rejectedValue": getattr(je, f)}])

    fs_batch_id = "fsb_" + secrets.token_hex(6).upper()
    async with engine.connect() as conn:
        used = (await conn.execute(select(finsight_batches.c.finsight_batch_id).where(and_(
            finsight_batches.c.tenant_id == tenant_id, finsight_batches.c.batch_id == batch.batchId)))).scalar()
    if used:
        return fs_error(409, "DUPLICATE_ENTRY",
                        f"batchId {batch.batchId} was already accepted as {used} for this tenant; use a new batchId",
                        request, batch_id=batch.batchId, headers=rl_headers)
    try:
        counts, totals = await _process(engine, tenant_id, fs_batch_id, batch)
    except IntegrityError:
        return fs_error(409, "CONCURRENT_MODIFICATION", "Concurrent write on the same records", request,
                        batch_id=batch.batchId, headers=rl_headers)
    now = utcnow()
    response = {"batchId": batch.batchId, "finsightBatchId": fs_batch_id, "tenantId": tenant_id, "domain": "gl",
                "status": "ACCEPTED", "receivedRecords": len(batch.records), "acceptedAt": iso(now),
                "statusUrl": f"{str(request.base_url).rstrip('/')}/api/v2/tenants/{tenant_id}/batches/{batch.batchId}",
                "idempotentReplay": False}
    async with engine.begin() as conn:
        await conn.execute(batch_requests.insert().values(tenant_id=tenant_id, idempotency_key=idem,
                                                          request_hash=req_hash, status_code=202, response=response))
    if fault == "504-after-commit":
        return fs_error(504, "GATEWAY_TIMEOUT", "Upstream timeout after the batch was stored (injected)", request,
                        batch_id=batch.batchId, headers=rl_headers)
    return JSONResponse(status_code=202, content=response,
                        headers={**rl_headers, "Location": response["statusUrl"],
                                 "X-Correlation-ID": request.headers.get("X-Correlation-ID", "")})


async def _process(engine, tenant: str, fs_batch_id: str, batch: JournalEntryBatchRequest):
    entries = [_normalise(r.journalEntry.model_dump(mode="python")) for r in batch.records]
    by_doc: dict[str, list[int]] = {}
    for i, e in enumerate(entries):
        by_doc.setdefault(e["documentId"], []).append(i)

    outcomes: list[dict] = [{} for _ in entries]
    async with engine.begin() as conn:
        for doc_id, idxs in by_doc.items():
            # Document-level rules: all lines of a document are accepted or rejected together
            doc_error: Optional[tuple[str, str]] = None
            if sum(Decimal(entries[i]["amountLC"]) for i in idxs) != 0:
                doc_error = ("BUSINESS_RULE_VIOLATION", "JE-BALANCE")
            elif any(entries[i]["glAccount"] not in COA for i in idxs):
                doc_error = ("REFERENTIAL_INTEGRITY", "GL-ACCOUNT-EXISTS")
            plans = []
            if doc_error is None:
                for i in idxs:
                    rec, e = batch.records[i], entries[i]
                    h = payload_hash(e)
                    known = (await conn.execute(select(record_keys.c.payload_hash).where(and_(
                        record_keys.c.tenant_id == tenant, record_keys.c.idempotency_key == rec.idempotencyKey)))).scalar()
                    if known is not None:
                        if known == h:
                            plans.append((i, "UNCHANGED", h))
                        else:
                            doc_error = ("DUPLICATE_ENTRY", "IDEMPOTENCY-PAYLOAD-MISMATCH")
                            break
                    else:
                        existing = (await conn.execute(select(journal_entries.c.finsight_record_id).where(and_(
                            journal_entries.c.tenant_id == tenant,
                            journal_entries.c.line_item_id == e["lineItemId"])))).scalar()
                        plans.append((i, "UPDATED" if existing else "CREATED", h))
            if doc_error is not None:
                for i in idxs:
                    outcomes[i] = {"outcome": "REJECTED", "errorCode": doc_error[0],
                                   "error": {"recordIndex": i, "businessKey": entries[i]["lineItemId"],
                                             "rule": doc_error[1], "issue": f"document {doc_id} rejected"}}
                continue
            for i, outcome, h in plans:
                rec, e = batch.records[i], entries[i]
                if outcome == "UNCHANGED":
                    rid = (await conn.execute(select(journal_entries.c.finsight_record_id).where(and_(
                        journal_entries.c.tenant_id == tenant,
                        journal_entries.c.line_item_id == e["lineItemId"])))).scalar()
                    outcomes[i] = {"outcome": "UNCHANGED", "finsightRecordId": rid}
                    continue
                values = dict(
                    tenant_id=tenant, line_item_id=e["lineItemId"], document_id=doc_id,
                    idempotency_key=rec.idempotencyKey, payload_hash=h, debit_credit=e["debitCreditIndicator"],
                    amount_lc=Decimal(e["amountLC"]), posting_date=e["postingDate"],
                    extraction_batch_id=e["lineage"]["extractionBatchId"], finsight_batch_id=fs_batch_id, payload=e,
                )
                if outcome == "CREATED":
                    rid = "fsr_" + secrets.token_hex(8)
                    await conn.execute(journal_entries.insert().values(finsight_record_id=rid, **values))
                else:
                    rid = (await conn.execute(
                        update(journal_entries)
                        .where(and_(journal_entries.c.tenant_id == tenant, journal_entries.c.line_item_id == e["lineItemId"]))
                        .values(**values, version=journal_entries.c.version + 1, updated_at=func.now())
                        .returning(journal_entries.c.finsight_record_id))).scalar_one()
                await conn.execute(record_keys.insert().values(tenant_id=tenant, idempotency_key=rec.idempotencyKey,
                                                               payload_hash=h, line_item_id=e["lineItemId"]))
                outcomes[i] = {"outcome": outcome, "finsightRecordId": rid}

        counts = {"received": len(entries), "created": 0, "updated": 0, "unchanged": 0, "deleted": 0, "rejected": 0}
        debit = credit = Decimal("0")
        for i, o in enumerate(outcomes):
            counts[o["outcome"].lower()] += 1
            if o["outcome"] != "REJECTED":
                a = Decimal(entries[i]["amountLC"])
                if entries[i]["debitCreditIndicator"] == "DEBIT":
                    debit += abs(a)
                else:
                    credit += abs(a)
        accepted = counts["received"] - counts["rejected"]
        totals = {"recordCount": accepted, "amountLCSum": f"{debit - credit:.2f}", "currency": "INR",
                  "debitSumLC": f"{debit:.2f}", "creditSumLC": f"{credit:.2f}"}
        await conn.execute(record_results.insert(), [
            {"finsight_batch_id": fs_batch_id, "record_index": i, "idempotency_key": batch.records[i].idempotencyKey,
             "business_key": entries[i]["lineItemId"], "outcome": o["outcome"],
             "finsight_record_id": o.get("finsightRecordId"), "error_code": o.get("errorCode"), "error": o.get("error")}
            for i, o in enumerate(outcomes)])
        await conn.execute(finsight_batches.insert().values(
            finsight_batch_id=fs_batch_id, tenant_id=tenant, batch_id=batch.batchId, domain="gl",
            status="COMPLETED_WITH_ERRORS" if counts["rejected"] else "COMPLETED", counts=counts,
            control_totals=totals, completed_at=func.now()))
    return counts, totals


@app.get(API + "/batches/{batch_id}", dependencies=SECURED)
async def batch_status(tenant_id: str, batch_id: str, request: Request):
    denied = await _authorise(request, "finsight.batches.read")
    if denied:
        return denied
    async with request.app.state.engine.connect() as conn:
        b = (await conn.execute(select(finsight_batches).where(and_(
            finsight_batches.c.tenant_id == tenant_id, finsight_batches.c.batch_id == batch_id)))).mappings().first()
    if b is None:
        return fs_error(404, "RESOURCE_NOT_FOUND", f"Batch {batch_id} not found", request, batch_id=batch_id)
    base = str(request.base_url).rstrip("/")
    return {"batchId": b["batch_id"], "finsightBatchId": b["finsight_batch_id"], "tenantId": tenant_id,
            "domain": b["domain"], "status": b["status"], "counts": b["counts"], "controlTotals": b["control_totals"],
            "receivedAt": iso(b["received_at"]), "completedAt": iso(b["completed_at"]) if b["completed_at"] else None,
            "recordsUrl": f"{base}/api/v2/tenants/{tenant_id}/batches/{batch_id}/records", "failureReason": None}


@app.get(API + "/batches/{batch_id}/records", dependencies=SECURED)
async def batch_records(tenant_id: str, batch_id: str, request: Request,
                        outcome: Optional[str] = None, limit: int = Query(1000, ge=1, le=1000),
                        cursor: Optional[str] = None):
    denied = await _authorise(request, "finsight.batches.read")
    if denied:
        return denied
    async with request.app.state.engine.connect() as conn:
        fsb = (await conn.execute(select(finsight_batches.c.finsight_batch_id).where(and_(
            finsight_batches.c.tenant_id == tenant_id, finsight_batches.c.batch_id == batch_id)))).scalar()
        if fsb is None:
            return fs_error(404, "RESOURCE_NOT_FOUND", f"Batch {batch_id} not found", request, batch_id=batch_id)
        q = select(record_results).where(record_results.c.finsight_batch_id == fsb)
        if outcome:
            q = q.where(record_results.c.outcome == outcome)
        if cursor:
            q = q.where(record_results.c.record_index > int(cursor))
        rows = (await conn.execute(q.order_by(record_results.c.record_index).limit(limit + 1))).mappings().all()
    more = len(rows) > limit
    rows = rows[:limit]
    data = [{"recordIndex": r["record_index"], "idempotencyKey": r["idempotency_key"], "businessKey": r["business_key"],
             "outcome": r["outcome"], "finsightRecordId": r["finsight_record_id"], "errorCode": r["error_code"],
             "error": r["error"]} for r in rows]
    return {"data": data, "pagination": {"limit": limit, "hasMore": more,
                                         "nextCursor": str(rows[-1]["record_index"]) if more else None}}


# ----------------------------------------------------------------------------- simulation controls
class FaultRequest(BaseModel):
    mode: str = Field(..., pattern="^(429|500|503|504|504-after-commit|409)$")
    count: int = Field(1, ge=1)
    tenant: Optional[str] = None
    retry_after: int = Field(1, ge=0)


@app.post("/admin/faults")
async def set_fault(req: FaultRequest, request: Request):
    f = request.app.state.faults
    f.mode, f.remaining, f.tenant, f.retry_after = req.mode, req.count, req.tenant, req.retry_after
    return {"mode": f.mode, "remaining": f.remaining, "tenant": f.tenant}


@app.delete("/admin/faults")
async def clear_faults(request: Request):
    request.app.state.faults = Faults()
    return {"mode": None}


@app.post("/admin/tenants/{tenant_id}/lock")
async def lock_tenant(tenant_id: str, request: Request):
    request.app.state.locked.add(tenant_id)
    return {"locked": sorted(request.app.state.locked)}


@app.post("/admin/tenants/{tenant_id}/unlock")
async def unlock_tenant(tenant_id: str, request: Request):
    request.app.state.locked.discard(tenant_id)
    return {"locked": sorted(request.app.state.locked)}


@app.post("/admin/tokens/expire")
async def expire_tokens(request: Request):
    async with request.app.state.engine.begin() as conn:
        r = await conn.execute(update(oauth_tokens).values(expires_at=utcnow() - timedelta(seconds=1)))
    return {"expired": r.rowcount}


@app.post("/admin/tokens/revoke")
async def revoke_tokens(request: Request):
    async with request.app.state.engine.begin() as conn:
        r = await conn.execute(update(oauth_tokens).values(revoked=True))
    return {"revoked": r.rowcount}


class SettingsRequest(BaseModel):
    token_ttl_seconds: Optional[int] = Field(None, ge=1)
    rate_limit_per_minute: Optional[int] = Field(None, ge=1)


@app.post("/admin/settings")
async def change_settings(req: SettingsRequest, request: Request):
    if req.token_ttl_seconds:
        request.app.state.token_ttl = req.token_ttl_seconds
    if req.rate_limit_per_minute:
        request.app.state.rate_limit = req.rate_limit_per_minute
    return {"token_ttl_seconds": request.app.state.token_ttl, "rate_limit_per_minute": request.app.state.rate_limit}


class ControlTotalsRequest(BaseModel):
    tenantId: str
    documentIds: list[str]


@app.post("/admin/control-totals")
async def control_totals(req: ControlTotalsRequest, request: Request):
    """Key-level control totals for the Reconciliation Service (sim stand-in for a FinSight report export)."""
    if not req.documentIds:
        return {"tenantId": req.tenantId, "documents": {}}
    async with request.app.state.engine.connect() as conn:
        rows = (await conn.execute(text(
            """
            SELECT document_id, count(*) AS lines,
                   coalesce(sum(abs(amount_lc)) FILTER (WHERE debit_credit = 'DEBIT'), 0) AS debit,
                   coalesce(sum(abs(amount_lc)) FILTER (WHERE debit_credit = 'CREDIT'), 0) AS credit
              FROM journal_entries
             WHERE tenant_id = :t AND document_id = ANY(:ids)
             GROUP BY document_id
            """
        ), {"t": req.tenantId, "ids": req.documentIds})).all()
    return {"tenantId": req.tenantId, "documents": {
        r.document_id: {"lineCount": r.lines, "debitLC": f"{r.debit:.2f}", "creditLC": f"{r.credit:.2f}"} for r in rows}}


class TamperRequest(BaseModel):
    tenantId: str
    lineItemId: str
    deltaAmount: Decimal


@app.post("/admin/tamper")
async def tamper(req: TamperRequest, request: Request):
    """Change a stored amount without touching SAP, to prove reconciliation finds it (TST-REC-001)."""
    async with request.app.state.engine.begin() as conn:
        r = await conn.execute(
            update(journal_entries)
            .where(and_(journal_entries.c.tenant_id == req.tenantId, journal_entries.c.line_item_id == req.lineItemId))
            .values(amount_lc=journal_entries.c.amount_lc + req.deltaAmount))
    return {"updated": r.rowcount}


class DeleteDocRequest(BaseModel):
    tenantId: str
    documentId: str


@app.post("/admin/delete-document")
async def delete_document(req: DeleteDocRequest, request: Request):
    """Lose a document in the target (missing-record break). Its keys are forgotten too, so a re-send recreates it."""
    async with request.app.state.engine.begin() as conn:
        lines = (await conn.execute(select(journal_entries.c.line_item_id).where(and_(
            journal_entries.c.tenant_id == req.tenantId, journal_entries.c.document_id == req.documentId)))).scalars().all()
        await conn.execute(delete(record_keys).where(and_(record_keys.c.tenant_id == req.tenantId,
                                                          record_keys.c.line_item_id.in_(lines))))
        r = await conn.execute(delete(journal_entries).where(and_(
            journal_entries.c.tenant_id == req.tenantId, journal_entries.c.document_id == req.documentId)))
    return {"deletedLines": r.rowcount}


@app.get("/admin/stats")
async def stats(request: Request):
    async with request.app.state.engine.connect() as conn:
        rows = (await conn.execute(text(
            "SELECT tenant_id, count(*) AS lines, count(DISTINCT document_id) AS docs FROM journal_entries GROUP BY tenant_id"
        ))).all()
        nb = (await conn.execute(select(func.count()).select_from(finsight_batches))).scalar_one()
    return {"tenants": {r.tenant_id: {"lines": r.lines, "documents": r.docs} for r in rows}, "batches": nb,
            "locked": sorted(request.app.state.locked), "fault": request.app.state.faults.mode}


@app.post("/admin/reset")
async def reset(request: Request):
    await truncate_all(request.app.state.engine, metadata)
    _reset_state(request.app)
    return {"reset": True}
