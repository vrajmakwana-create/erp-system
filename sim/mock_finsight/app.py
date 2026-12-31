"""Mock Zetheta FinSight 4.2: the destination API that the loaders send data to.

Run:  uvicorn sim.mock_finsight.app:app --port 8002

Implements api/API_FinSight_Destination.yaml:
- POST /oauth2/token (client_credentials and refresh_token grants, scopes);
- POST /api/v2/tenants/{tenantId}/journal-entries:batch with Idempotency-Key, X-RateLimit-* headers,
  Retry-After on 429, every FinSight error code, all-or-nothing per document and the balance check;
- the batch endpoints of DST-002 to DST-012 and the cost/profit centre PUTs (domain_api.py);
- GET  /api/v2/tenants/{tenantId}/batches/{batchId} (batch status) and .../records (per-record results).
Processing is synchronous: the batch is COMPLETED when the 202 is returned (production is asynchronous).
The /admin endpoints are simulation controls: fault injection, tenant lock, token expiry, tampering
and control totals for reconciliation.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sys
import time
import uuid
from base64 import b64decode, urlsafe_b64decode, urlsafe_b64encode
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional

from fastapi import Depends, FastAPI, Form, Header, Query, Request
from fastapi.openapi.models import OAuthFlowClientCredentials, OAuthFlows
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2, HTTPBearer
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import and_, delete, func, select, text, tuple_, update
from sqlalchemy.exc import IntegrityError

from sim.common.config import get_settings
from sim.common.db import make_engine, truncate_all
from sim.common.reference_data import COA, ISO_4217
from sim.contracts import JournalEntryBatchRequest
from sim.mock_finsight import domain_api
from sim.mock_finsight.models import (
    batch_requests, domain_record_keys, domain_records, finsight_batches, metadata, oauth_tokens, record_results,
)

GL = "gl"  # journal entry lines are stored in domain_records with domain = 'gl'
GL_DOCUMENT = domain_records.c.payload["documentId"].astext
GL_POSTING_DATE = domain_records.c.payload["postingDate"].astext


def _gl_rows(tenant: str):
    """Condition for the journal entry lines of a tenant."""
    return and_(domain_records.c.tenant_id == tenant, domain_records.c.domain == GL)

API = "/api/v2/tenants/{tenant_id}"
ALL_SCOPES = {
    "finsight.gl.write", "finsight.ap.write", "finsight.ar.write", "finsight.masterdata.write",
    "finsight.procurement.write", "finsight.sales.write", "finsight.assets.write", "finsight.treasury.write",
    "finsight.planning.write", "finsight.inventory.write", "finsight.batches.read",
}
RETRYABLE = {"RATE_LIMITED", "INTERNAL_ERROR", "SERVICE_UNAVAILABLE", "GATEWAY_TIMEOUT",
             "CONCURRENT_MODIFICATION", "TOKEN_EXPIRED"}


class Faults:
    """A fault injected through /admin/faults, applied to the next `remaining` batch calls."""

    def __init__(self) -> None:
        self.mode: Optional[str] = None
        self.remaining = 0
        self.tenant: Optional[str] = None  # None = any tenant
        self.retry_after = 1

    def take(self, tenant: str) -> Optional[str]:
        """Return the fault mode for this call, or None if the call should succeed."""
        if not self.mode or self.remaining <= 0 or (self.tenant and self.tenant != tenant):
            return None
        self.remaining -= 1
        mode = self.mode
        if self.remaining <= 0:
            self.mode = None
        return mode


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.engine = make_engine(settings.finsight_db_url)
    _reset_state(app)
    yield
    await app.state.engine.dispose()


def _reset_state(app: FastAPI) -> None:
    settings = get_settings()
    app.state.faults = Faults()
    app.state.locked = set()
    app.state.token_ttl = settings.finsight_token_ttl_seconds
    app.state.rate_limit = settings.finsight_rate_limit_per_minute
    app.state.windows = {}  # tenant -> [window_start_epoch_minute, count]


app = FastAPI(title="Mock Zetheta FinSight (DST-001 to DST-012)", lifespan=lifespan)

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


def iso(moment: datetime) -> str:
    """UTC timestamp in ISO 8601 with a "Z" suffix."""
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def fs_error(status: int, code: str, message: str, request: Request, *, batch_id: str | None = None,
             details: list | None = None, headers: dict | None = None) -> JSONResponse:
    """Error response in the FinSight format. `code` decides the `retryable` flag."""
    body = {"error": {
        "code": code, "httpStatus": status, "message": message, "retryable": code in RETRYABLE,
        "correlationId": request.headers.get("X-Correlation-ID") or str(uuid.uuid4()),
        "batchId": batch_id, "timestamp": iso(utcnow()), "details": details or [],
    }}
    response_headers = {"X-Correlation-ID": body["error"]["correlationId"], **(headers or {})}
    if status == 401:
        response_headers["WWW-Authenticate"] = f'Bearer error="invalid_token", error_description="{code}"'
    return JSONResponse(status_code=status, content=body, headers=response_headers)


# OAuth 2.0

def _token_response(row: dict) -> dict:
    return {"access_token": row["access_token"], "token_type": "Bearer",
            "expires_in": int((row["expires_at"] - utcnow()).total_seconds()),
            "scope": row["scopes"], "refresh_token": row["refresh_token"]}


def _oauth_error(status: int, error: str, description: Optional[str] = None) -> JSONResponse:
    content = {"error": error}
    if description is not None:
        content["error_description"] = description
    return JSONResponse(status_code=status, content=content)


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
    settings = get_settings()
    if authorization and authorization.lower().startswith("basic "):
        client_id, _, client_secret = b64decode(authorization[6:]).decode().partition(":")
    engine = request.app.state.engine
    now = utcnow()
    if grant_type == "client_credentials":
        valid_client = client_id == settings.finsight_client_id and secrets.compare_digest(
            client_secret or "", settings.finsight_client_secret)
        if not valid_client:
            return _oauth_error(401, "invalid_client", "Client authentication failed")
        scopes = set((scope or "finsight.gl.write finsight.batches.read").split())
        if not scopes <= ALL_SCOPES:
            return _oauth_error(400, "invalid_scope", f"unknown scopes {sorted(scopes - ALL_SCOPES)}")
    elif grant_type == "refresh_token":
        async with engine.connect() as conn:
            query = select(oauth_tokens).where(oauth_tokens.c.refresh_token == (refresh_token or ""))
            old_token = (await conn.execute(query)).mappings().first()
        if not old_token or old_token["revoked"] or old_token["refresh_expires_at"] <= now:
            return _oauth_error(400, "invalid_grant", "refresh token invalid or expired")
        client_id, scopes = old_token["client_id"], set(old_token["scopes"].split())
        # A refresh token can be used once: the old access token is revoked
        async with engine.begin() as conn:
            same_token = oauth_tokens.c.access_token == old_token["access_token"]
            await conn.execute(update(oauth_tokens).where(same_token).values(revoked=True))
    else:
        return _oauth_error(400, "unsupported_grant_type")

    row = {"access_token": secrets.token_hex(32), "refresh_token": secrets.token_hex(32),
           "client_id": client_id, "scopes": " ".join(sorted(scopes)),
           "expires_at": now + timedelta(seconds=request.app.state.token_ttl),
           "refresh_expires_at": now + timedelta(hours=24), "revoked": False}
    async with engine.begin() as conn:
        await conn.execute(oauth_tokens.insert().values(**row))
    return _token_response(row)


async def _authorise(request: Request, required_scope: str) -> Optional[JSONResponse]:
    """Check the bearer token. Returns an error response, or None when the call may go ahead."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return fs_error(401, "INVALID_TOKEN", "Missing bearer token", request)
    async with request.app.state.engine.connect() as conn:
        query = select(oauth_tokens).where(oauth_tokens.c.access_token == auth[7:])
        token_row = (await conn.execute(query)).mappings().first()
    if token_row is None or token_row["revoked"]:
        return fs_error(401, "INVALID_TOKEN", "Token is malformed, revoked, or from wrong issuer", request)
    if token_row["expires_at"] <= utcnow():
        return fs_error(401, "TOKEN_EXPIRED", "OAuth 2.0 access token has expired", request)
    if required_scope not in token_row["scopes"].split():
        return fs_error(403, "INSUFFICIENT_SCOPE", f"Token lacks scope {required_scope}", request)
    return None


def _rate_limit(request: Request, tenant: str) -> tuple[bool, dict]:
    """Count this call in the tenant's per-minute window. Returns (allowed, X-RateLimit-* headers)."""
    limit = request.app.state.rate_limit
    minute = int(time.time() // 60)
    window = request.app.state.windows.setdefault(tenant, [minute, 0])  # [minute, calls so far]
    if window[0] != minute:
        window[0], window[1] = minute, 0
    allowed = window[1] < limit
    if allowed:
        window[1] += 1
    reset = (minute + 1) * 60
    headers = {"X-RateLimit-Limit": str(limit), "X-RateLimit-Remaining": str(max(0, limit - window[1])),
               "X-RateLimit-Reset": str(reset)}
    if not allowed:
        headers["Retry-After"] = str(max(1, int(reset - time.time())))
    return allowed, headers


# Journal entry batch endpoint

def _normalise(value: Any) -> Any:
    """Make a dumped pydantic value JSON friendly: Decimal -> "0.00" string, dates -> ISO strings."""
    if isinstance(value, dict):
        return {key: _normalise(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalise(item) for item in value]
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def payload_hash(entry: dict) -> str:
    """SHA-256 of a journal entry without its lineage, used to spot a resend with a changed payload."""
    body = {key: value for key, value in entry.items() if key != "lineage"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _validation_error(exc: ValidationError, request: Request, batch_id: str | None) -> JSONResponse:
    """400 response for a body that fails schema validation; the error code depends on the bad fields."""
    details = [{"field": ".".join(str(part) for part in error["loc"]), "issue": error["msg"],
                "rejectedValue": None if error.get("input") is None else str(error.get("input"))[:100]}
               for error in exc.errors()[:50]]
    fields = " ".join(detail["field"] for detail in details)
    if "postingDate" in fields or "documentDate" in fields:
        code = "INVALID_DATE_FORMAT"
    elif "Currency" in fields:
        code = "INVALID_CURRENCY_CODE"
    else:
        code = "INVALID_REQUEST"
    return fs_error(400, code, "Request body fails JSON schema validation", request, batch_id=batch_id,
                    details=details)


def _example_record(line: int, gl_account: str, debit_credit: str, amount: float,
                    cost_centre: str | None) -> dict:
    """One record of the Swagger example batch."""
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
            "debitCreditIndicator": debit_credit, "isNegativePosting": False,
            "amountLC": amount, "amountTC": amount, "amountGC": amount,
            "localCurrency": "INR", "transactionCurrency": "INR", "groupCurrency": "INR",
            "costCentre": cost_centre, "profitCentre": "101000", "segment": "MFG_AUTO",
            "tradingPartner": None, "taxComponent": None, "gst": None,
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
        "description": "JournalEntryBatchRequest (api/API_FinSight_Destination.yaml, DST-001). "
                       "Max 1,000 records. The lines of a document must sum to 0.",
        "content": {"application/json": {
            "schema": {"type": "object",
                       "required": ["batchId", "sourceSystem", "domain", "recordCount", "records"]},
            "example": EXAMPLE_BATCH,
        }},
    }
}


def _injected_fault_response(fault: Optional[str], request: Request, rate_headers: dict,
                             retry_after: int) -> Optional[JSONResponse]:
    """Error response for an injected fault that fails the call before anything is stored."""
    if fault == "429":
        return fs_error(429, "RATE_LIMITED", "Rate limit exceeded (injected)", request,
                        headers={**rate_headers, "Retry-After": str(retry_after)})
    if fault == "500":
        return fs_error(500, "INTERNAL_ERROR", "Unexpected platform error (injected)", request,
                        headers=rate_headers)
    if fault == "503":
        return fs_error(503, "SERVICE_UNAVAILABLE", "Platform under maintenance (injected)", request,
                        headers={**rate_headers, "Retry-After": "60"})
    if fault == "504":
        return fs_error(504, "GATEWAY_TIMEOUT", "Upstream service timeout (injected)", request,
                        headers=rate_headers)
    if fault == "409":
        message = "Another process is modifying the resource (injected)"
        return fs_error(409, "CONCURRENT_MODIFICATION", message, request, headers=rate_headers)
    return None


async def _previous_answer(engine, tenant_id: str, idempotency_header: str, request_hash: str,
                           request: Request, rate_headers: dict) -> Optional[JSONResponse]:
    """Handle a reused Idempotency-Key: replay the stored answer for the same body, 409 for a different one.

    Returns None when the key is new.
    """
    async with engine.connect() as conn:
        query = select(batch_requests).where(and_(
            batch_requests.c.tenant_id == tenant_id, batch_requests.c.idempotency_key == idempotency_header))
        prior = (await conn.execute(query)).mappings().first()
    if not prior:
        return None
    if prior["request_hash"] == request_hash:
        body = {**prior["response"], "idempotentReplay": True}
        return JSONResponse(status_code=prior["status_code"], content=body,
                            headers={**rate_headers, "Idempotent-Replayed": "true"})
    return fs_error(409, "DUPLICATE_ENTRY", "Idempotency-Key reused with a different request body",
                    request, headers=rate_headers)


def _check_batch(batch: JournalEntryBatchRequest, tenant_id: str, request: Request,
                 rate_headers: dict) -> Optional[JSONResponse]:
    """Checks beyond the schema: record count, tenant of every record, ISO 4217 currency codes."""
    if batch.recordCount != len(batch.records):
        return fs_error(400, "INVALID_REQUEST", "recordCount does not equal the number of records", request,
                        batch_id=batch.batchId, headers=rate_headers)
    for i, record in enumerate(batch.records):
        entry = record.journalEntry
        if entry.tenantId != tenant_id:
            detail = {"recordIndex": i, "field": "journalEntry.tenantId", "issue": "tenant mismatch"}
            return fs_error(400, "INVALID_REQUEST", "tenantId in body differs from path (cross-tenant guard)",
                            request, batch_id=batch.batchId, headers=rate_headers, details=[detail])
        for field in ("localCurrency", "transactionCurrency", "groupCurrency"):
            currency = getattr(entry, field)
            if currency not in ISO_4217:
                detail = {"recordIndex": i, "field": f"journalEntry.{field}", "rejectedValue": currency}
                return fs_error(400, "INVALID_CURRENCY_CODE", f"{field} is not a valid ISO 4217 code",
                                request, batch_id=batch.batchId, headers=rate_headers, details=[detail])
    return None


@app.post(API + "/journal-entries:batch", dependencies=SECURED, openapi_extra=BATCH_OPENAPI,
          summary="DST-001 Create journal entry lines in batch")
async def post_journal_entries(
    tenant_id: str,
    request: Request,
    idempotency_key: Optional[str] = Header(
        None, alias="Idempotency-Key",
        description="Required. Any unique string per call, e.g. demo-001. "
                    "Same key + same body = stored answer replayed; "
                    "same key + different body = 409 DUPLICATE_ENTRY."),
    x_correlation_id: Optional[str] = Header(
        None, alias="X-Correlation-ID", description="Optional UUID for tracing"),
    x_batch_id: Optional[str] = Header(
        None, alias="X-Batch-ID", description="Optional, same as body batchId"),
    x_source_system: Optional[str] = Header(
        None, alias="X-Source-System", description="Optional, e.g. S4H-MER-DEV"),
):
    # The header parameters above only document the headers for Swagger;
    # the checks below read request.headers.
    state = request.app.state
    denied = await _authorise(request, "finsight.gl.write")
    if denied:
        return denied
    if tenant_id in state.locked:
        return fs_error(403, "TENANT_LOCKED", f"Tenant {tenant_id} is locked", request)
    allowed, rate_headers = _rate_limit(request, tenant_id)
    if not allowed:
        return fs_error(429, "RATE_LIMITED", "Rate limit exceeded", request, headers=rate_headers)
    fault = state.faults.take(tenant_id)
    fault_response = _injected_fault_response(fault, request, rate_headers, state.faults.retry_after)
    if fault_response is not None:
        return fault_response

    idempotency_header = request.headers.get("Idempotency-Key")
    if not idempotency_header:
        return fs_error(400, "INVALID_REQUEST", "Idempotency-Key header is required", request,
                        headers=rate_headers)
    raw_body = await request.body()
    request_hash = hashlib.sha256(raw_body).hexdigest()
    engine = state.engine
    previous = await _previous_answer(engine, tenant_id, idempotency_header, request_hash, request,
                                      rate_headers)
    if previous is not None:
        return previous

    try:
        parsed = json.loads(raw_body, parse_float=Decimal)
    except ValueError:
        return fs_error(400, "INVALID_REQUEST", "Body is not valid JSON", request, headers=rate_headers)
    try:
        batch = JournalEntryBatchRequest.model_validate(parsed)
    except ValidationError as exc:
        return _validation_error(exc, request, parsed.get("batchId") if isinstance(parsed, dict) else None)
    invalid = _check_batch(batch, tenant_id, request, rate_headers)
    if invalid is not None:
        return invalid

    finsight_batch_id = "fsb_" + secrets.token_hex(6).upper()
    async with engine.connect() as conn:
        query = select(finsight_batches.c.finsight_batch_id).where(and_(
            finsight_batches.c.tenant_id == tenant_id, finsight_batches.c.batch_id == batch.batchId))
        used_by = (await conn.execute(query)).scalar()
    if used_by:
        message = (f"batchId {batch.batchId} was already accepted as {used_by} for this tenant; "
                   "use a new batchId")
        return fs_error(409, "DUPLICATE_ENTRY", message, request, batch_id=batch.batchId,
                        headers=rate_headers)
    try:
        await _process(engine, tenant_id, finsight_batch_id, batch)
    except IntegrityError:
        return fs_error(409, "CONCURRENT_MODIFICATION", "Concurrent write on the same records", request,
                        batch_id=batch.batchId, headers=rate_headers)

    status_url = f"{str(request.base_url).rstrip('/')}/api/v2/tenants/{tenant_id}/batches/{batch.batchId}"
    response = {"batchId": batch.batchId, "finsightBatchId": finsight_batch_id, "tenantId": tenant_id,
                "domain": "gl", "status": "ACCEPTED", "receivedRecords": len(batch.records),
                "acceptedAt": iso(utcnow()), "statusUrl": status_url, "idempotentReplay": False}
    async with engine.begin() as conn:
        await conn.execute(batch_requests.insert().values(
            tenant_id=tenant_id, idempotency_key=idempotency_header, request_hash=request_hash,
            status_code=202, response=response))
    if fault == "504-after-commit":
        # The batch is stored but the caller sees a timeout, so its retry must be answered by the replay
        return fs_error(504, "GATEWAY_TIMEOUT", "Upstream timeout after the batch was stored (injected)",
                        request, batch_id=batch.batchId, headers=rate_headers)
    return JSONResponse(status_code=202, content=response,
                        headers={**rate_headers, "Location": response["statusUrl"],
                                 "X-Correlation-ID": request.headers.get("X-Correlation-ID", "")})


async def _find_record_id(conn, tenant: str, line_item_id: str) -> Optional[str]:
    query = select(domain_records.c.finsight_record_id).where(
        _gl_rows(tenant), domain_records.c.business_key == line_item_id)
    return (await conn.execute(query)).scalar()


async def _plan_document(conn, tenant: str, batch: JournalEntryBatchRequest, entries: list[dict],
                         indexes: list[int]) -> tuple[Optional[tuple[str, str]], list[tuple[int, str, str]]]:
    """Decide what happens to each line of one document.

    Returns (error, plans). `error` is (error code, rule) when the whole document is rejected;
    otherwise `plans` holds (record index, "CREATED" | "UPDATED" | "UNCHANGED", payload hash) per line.
    """
    if sum(Decimal(entries[i]["amountLC"]) for i in indexes) != 0:
        return ("BUSINESS_RULE_VIOLATION", "JE-BALANCE"), []
    if any(entries[i]["glAccount"] not in COA for i in indexes):
        return ("REFERENTIAL_INTEGRITY", "GL-ACCOUNT-EXISTS"), []
    plans = []
    for i in indexes:
        record, entry = batch.records[i], entries[i]
        digest = payload_hash(entry)
        query = select(domain_record_keys.c.payload_hash).where(and_(
            domain_record_keys.c.tenant_id == tenant, domain_record_keys.c.domain == GL,
            domain_record_keys.c.idempotency_key == record.idempotencyKey))
        known_hash = (await conn.execute(query)).scalar()
        if known_hash is not None:
            if known_hash != digest:
                return ("DUPLICATE_ENTRY", "IDEMPOTENCY-PAYLOAD-MISMATCH"), []
            plans.append((i, "UNCHANGED", digest))
        else:
            existing = await _find_record_id(conn, tenant, entry["lineItemId"])
            plans.append((i, "UPDATED" if existing else "CREATED", digest))
    return None, plans


async def _store_line(conn, tenant: str, finsight_batch_id: str, document_id: str, record, entry: dict,
                      outcome: str, digest: str) -> dict:
    """Insert or update one journal entry line and remember its idempotency key. Returns its outcome."""
    if outcome == "UNCHANGED":
        record_id = await _find_record_id(conn, tenant, entry["lineItemId"])
        return {"outcome": "UNCHANGED", "finsightRecordId": record_id}
    values = dict(
        tenant_id=tenant, domain=GL, business_key=entry["lineItemId"], idempotency_key=record.idempotencyKey,
        payload_hash=digest, extraction_batch_id=entry["lineage"]["extractionBatchId"],
        finsight_batch_id=finsight_batch_id, payload=entry,
    )
    if outcome == "CREATED":
        record_id = "fsr_" + secrets.token_hex(8)
        await conn.execute(domain_records.insert().values(finsight_record_id=record_id, **values))
    else:
        record_id = (await conn.execute(
            update(domain_records)
            .where(_gl_rows(tenant), domain_records.c.business_key == entry["lineItemId"])
            .values(**values, version=domain_records.c.version + 1)
            .returning(domain_records.c.finsight_record_id))).scalar_one()
    await conn.execute(domain_record_keys.insert().values(
        tenant_id=tenant, domain=GL, idempotency_key=record.idempotencyKey, payload_hash=digest,
        business_key=entry["lineItemId"]))
    return {"outcome": outcome, "finsightRecordId": record_id}


def _counts_and_totals(entries: list[dict], outcomes: list[dict]) -> tuple[dict, dict]:
    """Outcome counts and control totals (debit and credit sums of the accepted lines) for a batch."""
    counts = {"received": len(entries), "created": 0, "updated": 0, "unchanged": 0, "deleted": 0,
              "rejected": 0}
    debit = credit = Decimal("0")
    for entry, outcome in zip(entries, outcomes):
        counts[outcome["outcome"].lower()] += 1
        if outcome["outcome"] != "REJECTED":
            amount = Decimal(entry["amountLC"])
            if entry["debitCreditIndicator"] == "DEBIT":
                debit += abs(amount)
            else:
                credit += abs(amount)
    accepted = counts["received"] - counts["rejected"]
    totals = {"recordCount": accepted, "amountLCSum": f"{debit - credit:.2f}", "currency": "INR",
              "debitSumLC": f"{debit:.2f}", "creditSumLC": f"{credit:.2f}"}
    return counts, totals


async def _process(engine, tenant: str, fs_batch_id: str, batch: JournalEntryBatchRequest):
    """Store a validated batch in one transaction and return (counts, control totals).

    All lines of a document are accepted or rejected together. Raises IntegrityError when another
    request writes the same lines at the same time.
    """
    entries = [_normalise(record.journalEntry.model_dump(mode="python")) for record in batch.records]
    indexes_by_document: dict[str, list[int]] = {}
    for i, entry in enumerate(entries):
        indexes_by_document.setdefault(entry["documentId"], []).append(i)

    outcomes: list[dict] = [{} for _ in entries]
    async with engine.begin() as conn:
        for document_id, indexes in indexes_by_document.items():
            document_error, plans = await _plan_document(conn, tenant, batch, entries, indexes)
            if document_error is not None:
                error_code, rule = document_error
                for i in indexes:
                    outcomes[i] = {"outcome": "REJECTED", "errorCode": error_code,
                                   "error": {"recordIndex": i, "businessKey": entries[i]["lineItemId"],
                                             "rule": rule, "issue": f"document {document_id} rejected"}}
                continue
            for i, outcome, digest in plans:
                outcomes[i] = await _store_line(conn, tenant, fs_batch_id, document_id, batch.records[i],
                                                entries[i], outcome, digest)

        counts, totals = _counts_and_totals(entries, outcomes)
        await conn.execute(record_results.insert(), [
            {"finsight_batch_id": fs_batch_id, "record_index": i,
             "idempotency_key": batch.records[i].idempotencyKey,
             "business_key": entries[i]["lineItemId"], "outcome": outcome["outcome"],
             "finsight_record_id": outcome.get("finsightRecordId"), "error_code": outcome.get("errorCode"),
             "error": outcome.get("error")}
            for i, outcome in enumerate(outcomes)])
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
        query = select(finsight_batches).where(and_(
            finsight_batches.c.tenant_id == tenant_id, finsight_batches.c.batch_id == batch_id))
        batch_row = (await conn.execute(query)).mappings().first()
    if batch_row is None:
        return fs_error(404, "RESOURCE_NOT_FOUND", f"Batch {batch_id} not found", request, batch_id=batch_id)
    base_url = str(request.base_url).rstrip("/")
    completed_at = batch_row["completed_at"]
    return {"batchId": batch_row["batch_id"], "finsightBatchId": batch_row["finsight_batch_id"],
            "tenantId": tenant_id, "domain": batch_row["domain"], "status": batch_row["status"],
            "counts": batch_row["counts"], "controlTotals": batch_row["control_totals"],
            "receivedAt": iso(batch_row["received_at"]),
            "completedAt": iso(completed_at) if completed_at else None,
            "recordsUrl": f"{base_url}/api/v2/tenants/{tenant_id}/batches/{batch_id}/records",
            "failureReason": None}


@app.get(API + "/batches/{batch_id}/records", dependencies=SECURED)
async def batch_records(tenant_id: str, batch_id: str, request: Request,
                        outcome: Optional[str] = None, limit: int = Query(1000, ge=1, le=1000),
                        cursor: Optional[str] = None):
    denied = await _authorise(request, "finsight.batches.read")
    if denied:
        return denied
    async with request.app.state.engine.connect() as conn:
        batch_query = select(finsight_batches.c.finsight_batch_id).where(and_(
            finsight_batches.c.tenant_id == tenant_id, finsight_batches.c.batch_id == batch_id))
        finsight_batch_id = (await conn.execute(batch_query)).scalar()
        if finsight_batch_id is None:
            return fs_error(404, "RESOURCE_NOT_FOUND", f"Batch {batch_id} not found", request,
                            batch_id=batch_id)
        query = select(record_results).where(record_results.c.finsight_batch_id == finsight_batch_id)
        if outcome:
            query = query.where(record_results.c.outcome == outcome)
        if cursor:
            query = query.where(record_results.c.record_index > int(cursor))
        # Read one row more than asked to know whether there is another page
        query = query.order_by(record_results.c.record_index).limit(limit + 1)
        rows = (await conn.execute(query)).mappings().all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    data = [{"recordIndex": row["record_index"], "idempotencyKey": row["idempotency_key"],
             "businessKey": row["business_key"], "outcome": row["outcome"],
             "finsightRecordId": row["finsight_record_id"], "errorCode": row["error_code"],
             "error": row["error"]}
            for row in rows]
    next_cursor = str(rows[-1]["record_index"]) if has_more else None
    return {"data": data, "pagination": {"limit": limit, "hasMore": has_more, "nextCursor": next_cursor}}


# Latest-data reads (no batch ID needed). Newest first, keyset pagination on (received_at, id).

def _encode_cursor(received_at: datetime, row_id: str) -> str:
    return urlsafe_b64encode(f"{iso(received_at)}|{row_id}".encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, str]:
    """Raises ValueError for a cursor that was not produced by _encode_cursor."""
    raw = urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    moment, row_id = raw.split("|", 1)
    return datetime.fromisoformat(moment.replace("Z", "+00:00")), row_id


def _as_utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


@app.get(API + "/journal-entries", dependencies=SECURED)
async def latest_journal_entries(tenant_id: str, request: Request, limit: int = Query(50, ge=1, le=500),
                                 since: Optional[datetime] = None, postingDate: Optional[str] = None,
                                 documentId: Optional[str] = None, cursor: Optional[str] = None):
    """Current version of the tenant's journal entry lines, most recently received first."""
    denied = await _authorise(request, "finsight.batches.read")
    if denied:
        return denied
    received_at = finsight_batches.c.received_at
    record_id = domain_records.c.finsight_record_id
    query = (select(domain_records, finsight_batches.c.batch_id, received_at)
             .join(finsight_batches, finsight_batches.c.finsight_batch_id == domain_records.c.finsight_batch_id)
             .where(_gl_rows(tenant_id)))
    if since:
        query = query.where(received_at > _as_utc(since))
    if postingDate:
        query = query.where(GL_POSTING_DATE == postingDate)
    if documentId:
        query = query.where(GL_DOCUMENT == documentId)
    if cursor:
        try:
            cursor_at, cursor_id = _decode_cursor(cursor)
        except (ValueError, UnicodeDecodeError):
            return fs_error(400, "INVALID_REQUEST", "cursor is not valid", request)
        query = query.where(tuple_(received_at, record_id) < tuple_(cursor_at, cursor_id))
    # Read one row more than asked to know whether there is another page
    query = query.order_by(received_at.desc(), record_id.desc()).limit(limit + 1)
    async with request.app.state.engine.connect() as conn:
        rows = (await conn.execute(query)).mappings().all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    data = [{"finsightRecordId": row["finsight_record_id"], "lineItemId": row["business_key"],
             "documentId": row["payload"]["documentId"],
             "debitCreditIndicator": row["payload"]["debitCreditIndicator"],
             "amountLC": str(row["payload"]["amountLC"]), "postingDate": row["payload"]["postingDate"],
             "version": row["version"], "batchId": row["batch_id"], "finsightBatchId": row["finsight_batch_id"],
             "extractionBatchId": row["extraction_batch_id"], "receivedAt": iso(row["received_at"]),
             "journalEntry": row["payload"]}
            for row in rows]
    next_cursor = _encode_cursor(rows[-1]["received_at"], rows[-1]["finsight_record_id"]) if has_more else None
    return {"tenantId": tenant_id, "data": data,
            "pagination": {"limit": limit, "hasMore": has_more, "nextCursor": next_cursor}}


@app.get(API + "/batches", dependencies=SECURED)
async def latest_batches(tenant_id: str, request: Request, limit: int = Query(20, ge=1, le=200),
                         status: Optional[str] = None, since: Optional[datetime] = None,
                         cursor: Optional[str] = None):
    """The tenant's batches, most recently received first."""
    denied = await _authorise(request, "finsight.batches.read")
    if denied:
        return denied
    received_at = finsight_batches.c.received_at
    fs_batch_id = finsight_batches.c.finsight_batch_id
    query = select(finsight_batches).where(finsight_batches.c.tenant_id == tenant_id)
    if status:
        query = query.where(finsight_batches.c.status == status)
    if since:
        query = query.where(received_at > _as_utc(since))
    if cursor:
        try:
            cursor_at, cursor_id = _decode_cursor(cursor)
        except (ValueError, UnicodeDecodeError):
            return fs_error(400, "INVALID_REQUEST", "cursor is not valid", request)
        query = query.where(tuple_(received_at, fs_batch_id) < tuple_(cursor_at, cursor_id))
    query = query.order_by(received_at.desc(), fs_batch_id.desc()).limit(limit + 1)
    async with request.app.state.engine.connect() as conn:
        rows = (await conn.execute(query)).mappings().all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    base_url = str(request.base_url).rstrip("/")
    data = [{"batchId": row["batch_id"], "finsightBatchId": row["finsight_batch_id"],
             "domain": row["domain"], "status": row["status"], "counts": row["counts"],
             "receivedAt": iso(row["received_at"]),
             "completedAt": iso(row["completed_at"]) if row["completed_at"] else None,
             "statusUrl": f"{base_url}/api/v2/tenants/{tenant_id}/batches/{row['batch_id']}",
             "recordsUrl": f"{base_url}/api/v2/tenants/{tenant_id}/batches/{row['batch_id']}/records"}
            for row in rows]
    next_cursor = _encode_cursor(rows[-1]["received_at"], rows[-1]["finsight_batch_id"]) if has_more else None
    return {"tenantId": tenant_id, "data": data,
            "pagination": {"limit": limit, "hasMore": has_more, "nextCursor": next_cursor}}


# Simulation controls

class FaultRequest(BaseModel):
    mode: str = Field(..., pattern="^(429|500|503|504|504-after-commit|409)$")
    count: int = Field(1, ge=1)
    tenant: Optional[str] = None
    retry_after: int = Field(1, ge=0)


@app.post("/admin/faults")
async def set_fault(req: FaultRequest, request: Request):
    faults = request.app.state.faults
    faults.mode = req.mode
    faults.remaining = req.count
    faults.tenant = req.tenant
    faults.retry_after = req.retry_after
    return {"mode": faults.mode, "remaining": faults.remaining, "tenant": faults.tenant}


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
        result = await conn.execute(update(oauth_tokens).values(expires_at=utcnow() - timedelta(seconds=1)))
    return {"expired": result.rowcount}


@app.post("/admin/tokens/revoke")
async def revoke_tokens(request: Request):
    async with request.app.state.engine.begin() as conn:
        result = await conn.execute(update(oauth_tokens).values(revoked=True))
    return {"revoked": result.rowcount}


class SettingsRequest(BaseModel):
    token_ttl_seconds: Optional[int] = Field(None, ge=1)
    rate_limit_per_minute: Optional[int] = Field(None, ge=1)


@app.post("/admin/settings")
async def change_settings(req: SettingsRequest, request: Request):
    if req.token_ttl_seconds:
        request.app.state.token_ttl = req.token_ttl_seconds
    if req.rate_limit_per_minute:
        request.app.state.rate_limit = req.rate_limit_per_minute
    return {"token_ttl_seconds": request.app.state.token_ttl,
            "rate_limit_per_minute": request.app.state.rate_limit}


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
            SELECT payload->>'documentId' AS document_id, count(*) AS lines,
                   coalesce(sum(abs((payload->>'amountLC')::numeric))
                            FILTER (WHERE payload->>'debitCreditIndicator' = 'DEBIT'), 0) AS debit,
                   coalesce(sum(abs((payload->>'amountLC')::numeric))
                            FILTER (WHERE payload->>'debitCreditIndicator' = 'CREDIT'), 0) AS credit
              FROM domain_records
             WHERE tenant_id = :t AND domain = 'gl' AND payload->>'documentId' = ANY(:ids)
             GROUP BY payload->>'documentId'
            """
        ), {"t": req.tenantId, "ids": req.documentIds})).all()
    documents = {row.document_id: {"lineCount": row.lines, "debitLC": f"{row.debit:.2f}",
                                   "creditLC": f"{row.credit:.2f}"}
                 for row in rows}
    return {"tenantId": req.tenantId, "documents": documents}


class TamperRequest(BaseModel):
    tenantId: str
    lineItemId: str
    deltaAmount: Decimal


@app.post("/admin/tamper")
async def tamper(req: TamperRequest, request: Request):
    """Change a stored journal entry amount without touching SAP, to prove reconciliation finds it."""
    async with request.app.state.engine.begin() as conn:
        result = await conn.execute(text(
            """
            UPDATE domain_records
               SET payload = jsonb_set(payload, '{amountLC}',
                                       to_jsonb(((payload->>'amountLC')::numeric + :delta)::text))
             WHERE tenant_id = :t AND domain = 'gl' AND business_key = :line
            """
        ), {"t": req.tenantId, "line": req.lineItemId, "delta": req.deltaAmount})
    return {"updated": result.rowcount}


class DeleteDocRequest(BaseModel):
    tenantId: str
    documentId: str


@app.post("/admin/delete-document")
async def delete_document(req: DeleteDocRequest, request: Request):
    """Delete a document in the target (missing-record break) and its keys, so a re-send recreates it."""
    same_document = and_(_gl_rows(req.tenantId), GL_DOCUMENT == req.documentId)
    async with request.app.state.engine.begin() as conn:
        line_ids = (await conn.execute(select(domain_records.c.business_key).where(same_document))).scalars().all()
        await conn.execute(delete(domain_record_keys).where(and_(
            domain_record_keys.c.tenant_id == req.tenantId, domain_record_keys.c.domain == GL,
            domain_record_keys.c.business_key.in_(line_ids))))
        result = await conn.execute(delete(domain_records).where(same_document))
    return {"deletedLines": result.rowcount}


@app.get("/admin/stats")
async def stats(request: Request):
    async with request.app.state.engine.connect() as conn:
        rows = (await conn.execute(text(
            "SELECT tenant_id, count(*) AS lines, count(DISTINCT payload->>'documentId') AS docs "
            "FROM domain_records WHERE domain = 'gl' GROUP BY tenant_id"
        ))).all()
        batch_count = (await conn.execute(select(func.count()).select_from(finsight_batches))).scalar_one()
        domain_rows = (await conn.execute(text(
            "SELECT domain, tenant_id, count(*) AS records FROM domain_records GROUP BY domain, tenant_id"
        ))).all()
    domains: dict[str, dict] = {}
    for row in domain_rows:
        domains.setdefault(row.domain, {})[row.tenant_id] = row.records
    return {"tenants": {row.tenant_id: {"lines": row.lines, "documents": row.docs} for row in rows},
            "domains": domains, "batches": batch_count, "locked": sorted(request.app.state.locked),
            "fault": request.app.state.faults.mode}


@app.post("/admin/reset")
async def reset(request: Request):
    await truncate_all(request.app.state.engine, metadata)
    _reset_state(request.app)
    return {"reset": True}


# DST-002 to DST-012 (payables, receivables, master data, ...) live in domain_api.py
domain_api.register(app, sys.modules[__name__])
