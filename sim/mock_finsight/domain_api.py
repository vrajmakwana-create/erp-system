"""DST-002 to DST-012 of mock FinSight: one batch endpoint per domain, plus the single-record PUT of
cost centres (DST-004) and profit centres (DST-005).

The batch endpoints behave like the journal entry endpoint in app.py: OAuth scope per domain, tenant lock,
rate limit, injected faults, Idempotency-Key replay, schema validation (sim/domain_contracts.py) and the
cross-tenant guard. Records are stored one by one in `domain_records`, keyed by the domain's business key:
CREATED, UPDATED, UNCHANGED (same record idempotency key and payload), DELETED (changeType DELETE) or
REJECTED (same idempotency key with a different payload, or DELETE of an unknown record).
`register(app, fs)` adds the routes; `fs` is the app module, whose helpers the routes share.
"""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.exc import IntegrityError

from sim.common.reference_data import ISO_4217
from sim.domain_contracts import ENDPOINTS, DomainBatchRequest, Endpoint
from sim.mock_finsight.models import (
    batch_requests, domain_record_keys, domain_records, finsight_batches, record_results,
)

_CURRENCY_FIELDS = ("localCurrency", "transactionCurrency", "accountCurrency", "currency")


def _plain(value: Any) -> Any:
    """JSON-friendly copy of a dumped model: Decimal -> exact string, dates -> ISO strings."""
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def payload_hash(entity: dict) -> str:
    """SHA-256 of an entity without its lineage (lineage changes on every resend)."""
    body = {key: value for key, value in entity.items() if key != "lineage"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _error_code_for(exc: ValidationError) -> str:
    """FinSight error code for a schema failure: dates and currencies have their own codes."""
    errors = exc.errors()
    if any(error["type"].startswith(("date", "datetime")) for error in errors):
        return "INVALID_DATE_FORMAT"
    if any("urrency" in str(error["loc"][-1]) for error in errors if error["loc"]):
        return "INVALID_CURRENCY_CODE"
    return "INVALID_REQUEST"


def _details(exc: ValidationError, prefix: tuple = ()) -> list[dict]:
    return [{"field": ".".join(str(part) for part in (*prefix, *error["loc"])), "issue": error["msg"],
             "rejectedValue": None if error.get("input") is None else str(error.get("input"))[:100]}
            for error in exc.errors()[:50]]


def _bad_currencies(entity: Any, path: str = "") -> list[str]:
    """Fields holding a currency code that is not ISO 4217."""
    found = []
    if isinstance(entity, dict):
        for key, value in entity.items():
            where = f"{path}.{key}" if path else key
            if key in _CURRENCY_FIELDS and isinstance(value, str) and value not in ISO_4217:
                found.append(where)
            else:
                found += _bad_currencies(value, where)
    elif isinstance(entity, list):
        for index, item in enumerate(entity):
            found += _bad_currencies(item, f"{path}[{index}]")
    return found


def _validate_records(fs, endpoint: Endpoint, batch: DomainBatchRequest, tenant_id: str, request: Request,
                      rate_headers: dict) -> tuple[list[BaseModel], Optional[JSONResponse]]:
    """Validate every record against the domain schema and the tenant of the path."""
    records = []
    for index, raw in enumerate(batch.records):
        try:
            record = endpoint.record.model_validate(raw)
        except ValidationError as exc:
            details = _details(exc, ("records", index))
            return [], fs.fs_error(400, _error_code_for(exc), "Request body fails JSON schema validation", request,
                                   batch_id=batch.batchId, details=details, headers=rate_headers)
        entity = getattr(record, endpoint.record_field)
        if entity.tenantId != tenant_id:
            detail = {"recordIndex": index, "field": f"{endpoint.record_field}.tenantId", "issue": "tenant mismatch"}
            return [], fs.fs_error(400, "INVALID_REQUEST", "tenantId in body differs from path (cross-tenant guard)",
                                   request, batch_id=batch.batchId, headers=rate_headers, details=[detail])
        bad = _bad_currencies(_plain(entity.model_dump(mode="python")))
        if bad:
            detail = {"recordIndex": index, "field": f"{endpoint.record_field}.{bad[0]}"}
            return [], fs.fs_error(400, "INVALID_CURRENCY_CODE", f"{bad[0]} is not a valid ISO 4217 code", request,
                                   batch_id=batch.batchId, headers=rate_headers, details=[detail])
        records.append(record)
    return records, None


async def _record_id(conn, tenant: str, domain: str, business_key: str) -> Optional[str]:
    query = select(domain_records.c.finsight_record_id).where(and_(
        domain_records.c.tenant_id == tenant, domain_records.c.domain == domain,
        domain_records.c.business_key == business_key))
    return (await conn.execute(query)).scalar()


async def apply_record(conn, endpoint: Endpoint, tenant: str, finsight_batch_id: str, record: BaseModel) -> dict:
    """Store one validated record and return its outcome (with businessKey, errorCode and error when rejected)."""
    domain = endpoint.domain
    entity = _plain(getattr(record, endpoint.record_field).model_dump(mode="python"))
    key = endpoint.business_key(entity)
    digest = payload_hash(entity)
    known_query = select(domain_record_keys.c.payload_hash).where(and_(
        domain_record_keys.c.tenant_id == tenant, domain_record_keys.c.domain == domain,
        domain_record_keys.c.idempotency_key == record.idempotencyKey))
    known_hash = (await conn.execute(known_query)).scalar()
    if known_hash is not None:
        if known_hash != digest:
            return {"businessKey": key, "outcome": "REJECTED", "errorCode": "DUPLICATE_ENTRY",
                    "error": {"businessKey": key, "rule": "IDEMPOTENCY-PAYLOAD-MISMATCH",
                              "issue": "idempotency key reused with a different payload"}}
        return {"businessKey": key, "outcome": "UNCHANGED",
                "finsightRecordId": await _record_id(conn, tenant, domain, key)}

    existing = await _record_id(conn, tenant, domain, key)
    if record.changeType == "DELETE":
        if existing is None:
            return {"businessKey": key, "outcome": "REJECTED", "errorCode": "RESOURCE_NOT_FOUND",
                    "error": {"businessKey": key, "rule": "DELETE-UNKNOWN", "issue": "no such record"}}
        await conn.execute(delete(domain_records).where(domain_records.c.finsight_record_id == existing))
        outcome, record_id = "DELETED", existing
    else:
        values = dict(tenant_id=tenant, domain=domain, business_key=key, idempotency_key=record.idempotencyKey,
                      payload_hash=digest, extraction_batch_id=entity["lineage"]["extractionBatchId"],
                      finsight_batch_id=finsight_batch_id, payload=entity)
        if existing is None:
            record_id = "fsr_" + secrets.token_hex(8)
            await conn.execute(domain_records.insert().values(finsight_record_id=record_id, **values))
            outcome = "CREATED"
        else:
            await conn.execute(update(domain_records).where(domain_records.c.finsight_record_id == existing)
                               .values(**values, version=domain_records.c.version + 1))
            outcome, record_id = "UPDATED", existing
    await conn.execute(domain_record_keys.insert().values(
        tenant_id=tenant, domain=domain, idempotency_key=record.idempotencyKey, payload_hash=digest,
        business_key=key))
    return {"businessKey": key, "outcome": outcome, "finsightRecordId": record_id}


async def _process(engine, endpoint: Endpoint, tenant: str, finsight_batch_id: str, batch: DomainBatchRequest,
                   records: list[BaseModel]) -> dict:
    """Store a validated batch in one transaction and return the outcome counts."""
    counts = {"received": len(records), "created": 0, "updated": 0, "unchanged": 0, "deleted": 0, "rejected": 0}
    async with engine.begin() as conn:
        outcomes = [await apply_record(conn, endpoint, tenant, finsight_batch_id, record) for record in records]
        for outcome in outcomes:
            counts[outcome["outcome"].lower()] += 1
        await conn.execute(record_results.insert(), [
            {"finsight_batch_id": finsight_batch_id, "record_index": index,
             "idempotency_key": records[index].idempotencyKey, "business_key": outcome["businessKey"],
             "outcome": outcome["outcome"], "finsight_record_id": outcome.get("finsightRecordId"),
             "error_code": outcome.get("errorCode"),
             "error": {**outcome["error"], "recordIndex": index} if outcome.get("error") else None}
            for index, outcome in enumerate(outcomes)])
        totals = {"recordCount": counts["received"] - counts["rejected"]}
        await conn.execute(finsight_batches.insert().values(
            finsight_batch_id=finsight_batch_id, tenant_id=tenant, batch_id=batch.batchId, domain=endpoint.domain,
            status="COMPLETED_WITH_ERRORS" if counts["rejected"] else "COMPLETED", counts=counts,
            control_totals=totals, completed_at=func.now()))
    return counts


async def _guard(fs, request: Request, tenant_id: str, scope: str) -> tuple[Optional[JSONResponse], dict, Optional[str]]:
    """Checks every write call makes first: token and scope, tenant lock, rate limit, injected fault.

    Returns (error response or None, rate-limit headers, fault mode taken for this call).
    """
    state = request.app.state
    denied = await fs._authorise(request, scope)
    if denied:
        return denied, {}, None
    if tenant_id in state.locked:
        return fs.fs_error(403, "TENANT_LOCKED", f"Tenant {tenant_id} is locked", request), {}, None
    allowed, rate_headers = fs._rate_limit(request, tenant_id)
    if not allowed:
        return fs.fs_error(429, "RATE_LIMITED", "Rate limit exceeded", request, headers=rate_headers), rate_headers, None
    fault = state.faults.take(tenant_id)
    response = fs._injected_fault_response(fault, request, rate_headers, state.faults.retry_after)
    return response, rate_headers, fault


def _add_batch_route(app: FastAPI, fs, endpoint: Endpoint) -> None:
    async def post_batch(tenant_id: str, request: Request):
        engine = request.app.state.engine
        refused, rate_headers, fault = await _guard(fs, request, tenant_id, endpoint.scope)
        if refused is not None:
            return refused
        idempotency_header = request.headers.get("Idempotency-Key")
        if not idempotency_header:
            return fs.fs_error(400, "INVALID_REQUEST", "Idempotency-Key header is required", request,
                               headers=rate_headers)
        raw_body = await request.body()
        request_hash = hashlib.sha256(raw_body).hexdigest()
        previous = await fs._previous_answer(engine, tenant_id, idempotency_header, request_hash, request,
                                             rate_headers)
        if previous is not None:
            return previous
        try:
            parsed = json.loads(raw_body, parse_float=Decimal)
        except ValueError:
            return fs.fs_error(400, "INVALID_REQUEST", "Body is not valid JSON", request, headers=rate_headers)
        try:
            batch = DomainBatchRequest.model_validate(parsed)
        except ValidationError as exc:
            batch_id = parsed.get("batchId") if isinstance(parsed, dict) else None
            return fs._validation_error(exc, request, batch_id)
        if batch.domain != endpoint.domain:
            return fs.fs_error(400, "INVALID_REQUEST", f"domain must be '{endpoint.domain}' for this endpoint",
                               request, batch_id=batch.batchId, headers=rate_headers)
        if batch.recordCount != len(batch.records):
            return fs.fs_error(400, "INVALID_REQUEST", "recordCount does not equal the number of records",
                               request, batch_id=batch.batchId, headers=rate_headers)
        records, invalid = _validate_records(fs, endpoint, batch, tenant_id, request, rate_headers)
        if invalid is not None:
            return invalid

        async with engine.connect() as conn:
            used_by = (await conn.execute(select(finsight_batches.c.finsight_batch_id).where(and_(
                finsight_batches.c.tenant_id == tenant_id, finsight_batches.c.batch_id == batch.batchId)))).scalar()
        if used_by:
            return fs.fs_error(409, "DUPLICATE_ENTRY", f"batchId {batch.batchId} was already accepted as {used_by} "
                               "for this tenant; use a new batchId", request, batch_id=batch.batchId,
                               headers=rate_headers)
        finsight_batch_id = "fsb_" + secrets.token_hex(6).upper()
        try:
            await _process(engine, endpoint, tenant_id, finsight_batch_id, batch, records)
        except IntegrityError:
            return fs.fs_error(409, "CONCURRENT_MODIFICATION", "Concurrent write on the same records", request,
                               batch_id=batch.batchId, headers=rate_headers)

        status_url = f"{str(request.base_url).rstrip('/')}/api/v2/tenants/{tenant_id}/batches/{batch.batchId}"
        response = {"batchId": batch.batchId, "finsightBatchId": finsight_batch_id, "tenantId": tenant_id,
                    "domain": endpoint.domain, "status": "ACCEPTED", "receivedRecords": len(records),
                    "acceptedAt": fs.iso(fs.utcnow()), "statusUrl": status_url, "idempotentReplay": False}
        async with engine.begin() as conn:
            await conn.execute(batch_requests.insert().values(
                tenant_id=tenant_id, idempotency_key=idempotency_header, request_hash=request_hash,
                status_code=202, response=response))
        if fault == "504-after-commit":
            return fs.fs_error(504, "GATEWAY_TIMEOUT", "Upstream timeout after the batch was stored (injected)",
                               request, batch_id=batch.batchId, headers=rate_headers)
        return JSONResponse(status_code=202, content=response,
                            headers={**rate_headers, "Location": status_url,
                                     "X-Correlation-ID": request.headers.get("X-Correlation-ID", "")})

    app.add_api_route(fs.API + f"/{endpoint.resource}:batch", post_batch, methods=["POST"],
                      dependencies=fs.SECURED, name=f"{endpoint.domain}_batch",
                      summary=f"{endpoint.dst_id} {endpoint.title} in batch",
                      openapi_extra={"requestBody": {"required": True, "content": {"application/json": {
                          "schema": {"type": "object",
                                     "required": ["batchId", "sourceSystem", "domain", "recordCount", "records"]}}}}})


def _add_put_route(app: FastAPI, fs, endpoint: Endpoint) -> None:
    async def put_record(tenant_id: str, record_id: str, request: Request):
        refused, rate_headers, _fault = await _guard(fs, request, tenant_id, endpoint.scope)
        if refused is not None:
            return refused
        try:
            record = endpoint.record.model_validate_json(await request.body())
        except ValidationError as exc:  # also raised for a body that is not JSON
            return fs.fs_error(400, _error_code_for(exc), "Request body fails JSON schema validation", request,
                               details=_details(exc), headers=rate_headers)
        entity = getattr(record, endpoint.record_field)
        if entity.tenantId != tenant_id or getattr(entity, endpoint.put_id_field) != record_id:
            return fs.fs_error(400, "INVALID_REQUEST", f"path tenantId and {endpoint.put_id_field} must equal the body",
                               request, headers=rate_headers)
        try:
            async with request.app.state.engine.begin() as conn:
                outcome = await apply_record(conn, endpoint, tenant_id, "put_" + secrets.token_hex(6), record)
        except IntegrityError:
            return fs.fs_error(409, "CONCURRENT_MODIFICATION", "Concurrent write on the same record", request,
                               headers=rate_headers)
        if outcome["outcome"] == "REJECTED":
            return fs.fs_error(409 if outcome["errorCode"] == "DUPLICATE_ENTRY" else 404, outcome["errorCode"],
                               outcome["error"]["issue"], request, headers=rate_headers)
        body = {"tenantId": tenant_id, "domain": endpoint.domain, "businessKey": outcome["businessKey"],
                "outcome": outcome["outcome"], "finsightRecordId": outcome["finsightRecordId"]}
        return JSONResponse(status_code=201 if outcome["outcome"] == "CREATED" else 200, content=body,
                            headers=rate_headers)

    app.add_api_route(fs.API + f"/{endpoint.resource}/{{record_id}}", put_record, methods=["PUT"],
                      dependencies=fs.SECURED, name=f"{endpoint.domain}_put",
                      summary=f"{endpoint.dst_id} Upsert a single {endpoint.record_field}")


# Simulation controls for the domain records

class DomainTotalsRequest(BaseModel):
    tenantId: str
    domain: str
    businessKeys: list[str]
    fields: list[str] = []


class DomainTamperRequest(BaseModel):
    tenantId: str
    domain: str
    businessKey: str
    field: str
    deltaAmount: Decimal


def _add_admin_routes(app: FastAPI) -> None:
    @app.post("/admin/domain-control-totals")
    async def domain_control_totals(req: DomainTotalsRequest, request: Request):
        """For the Reconciliation Service: which records exist, with the values of `fields` (sim stand-in
        for a FinSight report export)."""
        if not req.businessKeys:
            return {"tenantId": req.tenantId, "domain": req.domain, "records": {}}
        query = select(domain_records.c.business_key, domain_records.c.payload).where(and_(
            domain_records.c.tenant_id == req.tenantId, domain_records.c.domain == req.domain,
            domain_records.c.business_key.in_(req.businessKeys)))
        async with request.app.state.engine.connect() as conn:
            rows = (await conn.execute(query)).all()
        records = {key: {field: payload.get(field) for field in req.fields} for key, payload in rows}
        return {"tenantId": req.tenantId, "domain": req.domain, "records": records}

    @app.post("/admin/domain-tamper")
    async def domain_tamper(req: DomainTamperRequest, request: Request):
        """Change a stored amount of a domain record without SAP knowing, to prove reconciliation finds it."""
        same_record = and_(domain_records.c.tenant_id == req.tenantId, domain_records.c.domain == req.domain,
                           domain_records.c.business_key == req.businessKey)
        async with request.app.state.engine.begin() as conn:
            payload = (await conn.execute(select(domain_records.c.payload).where(same_record))).scalar()
            if payload is None or req.field not in payload:
                return {"updated": 0}
            payload = {**payload, req.field: str(Decimal(str(payload[req.field])) + req.deltaAmount)}
            await conn.execute(update(domain_records).where(same_record).values(payload=payload))
        return {"updated": 1}


def register(app: FastAPI, fs) -> None:
    """Add the DST-002..DST-012 routes and their admin helpers to the mock FinSight app."""
    for endpoint in ENDPOINTS.values():
        _add_batch_route(app, fs, endpoint)
        if endpoint.put_id_field:
            _add_put_route(app, fs, endpoint)
    _add_admin_routes(app)
