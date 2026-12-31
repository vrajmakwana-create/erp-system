"""Mock SAP S/4HANA Gateway: serves the 12 SAP sources the way SAP's OData delta services do.

The extraction agent reads the GL source (SRC-001) from this app. The other sources (SRC-002 to SRC-012,
listed in sources.py) have the same OData behaviour, each with its own table and delta tokens.
Run:  uvicorn sim.mock_sap.app:app --port 8001

OData behaviour (contract in api/API_SAP_Source.yaml):
- the first call without a token is the initial load; later calls pass `!deltatoken='<token>'`;
- results come in pages of `$top` rows (max 50,000); `__next` carries a `$skiptoken` for the next page
  and the last page carries `__delta` with the token for the next delta call;
- `$inlinecount=allpages` returns `__count` for the whole request so the client can check it got every row;
- SRC-011 (budget vs actual) is a full extraction: it always returns the current totals and no `__delta`.
The /admin endpoints are simulation controls, not part of SAP: generate postings, inject faults, reset.
"""
from __future__ import annotations

import asyncio
import random
import re
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field
from sqlalchemy import Table, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from sim.common.config import get_settings
from sim.common.db import make_engine, truncate_all
from sim.common.time_windows import today_ist
from sim.mock_sap import generator as gen
from sim.mock_sap.models import acdoca_log, metadata
from sim.mock_sap.source_generators import GenContext
from sim.mock_sap.sources import BASE, SOURCES, Source, find_source

GL_SERVICE = f"{BASE}/ZFI_GL_JOURNALENTRY_ODP_SRV/FactsOfJournalEntryItem"
RECON_SERVICE = f"{BASE}/ZFI_GL_RECON_SRV/DocumentTotals"
MAX_TOP = 50000

security = HTTPBasic(auto_error=False)

# Matches a company code filter such as "RBUKRS eq 'MC01'" in $filter
_COMPANY_CODE_FILTER = re.compile(r"RBUKRS eq '([A-Z0-9]{4})'")


class FaultState:
    """A fault injected through /admin/faults, applied to the next `remaining` OData calls."""

    def __init__(self) -> None:
        self.mode: Optional[str] = None
        self.remaining = 0
        self.skip = 0  # number of calls that still succeed before the fault starts
        self.delay = 65.0  # seconds to hang in "timeout" mode

    def take(self) -> Optional[str]:
        """Return the fault mode for this call, or None if the call should succeed."""
        if not self.mode or self.remaining <= 0:
            return None
        if self.skip > 0:
            self.skip -= 1
            return None
        self.remaining -= 1
        mode = self.mode
        if self.remaining <= 0:
            self.mode = None
        return mode


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.engine = make_engine(get_settings().sap_db_url)
    app.state.faults = FaultState()
    app.state.gen_lock = asyncio.Lock()
    yield
    await app.state.engine.dispose()


app = FastAPI(title="Mock SAP S/4HANA (SRC-001 to SRC-012)", lifespan=lifespan)


def sap_error(status: int, code: str, message: str) -> JSONResponse:
    """Error response in the SAP Gateway JSON format."""
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": {"lang": "en", "value": message}}},
    )


def check_auth(credentials: Optional[HTTPBasicCredentials] = Depends(security)) -> None:
    """Check the basic auth user and password of the technical user; raises 401 otherwise."""
    settings = get_settings()
    authorised = (
        credentials is not None
        and secrets.compare_digest(credentials.username, settings.sap_user)
        and secrets.compare_digest(credentials.password, settings.sap_password)
    )
    if not authorised:
        raise HTTPException(status_code=401, detail="Logon failed for technical user",
                            headers={"WWW-Authenticate": 'Basic realm="SAP NetWeaver"'})


def encode_token(seq: int) -> str:
    """Delta token for a change sequence number, for example 42 -> "D000000000042"."""
    return f"D{seq:012d}"


def decode_token(token: str) -> int:
    """Change sequence number from a delta token (quotes allowed). Raises ValueError if malformed."""
    cleaned = token.strip().strip("'")
    if not re.fullmatch(r"D\d{12}", cleaned):
        raise ValueError(f"unknown delta token {token!r}")
    return int(cleaned[1:])


async def apply_fault(request: Request) -> Optional[JSONResponse]:
    """Apply an injected fault: return an error response, hang, or mark the page to lose a row."""
    mode = request.app.state.faults.take()
    if mode is None:
        return None
    if mode == "timeout":
        await asyncio.sleep(request.app.state.faults.delay)
        return None
    if mode == "503":
        return sap_error(503, "/IWFND/CM_BEC/026", "Service unavailable (Web Dispatcher)")
    if mode == "500":
        return sap_error(500, "/IWBEP/CM_MGW_RT/020", "Internal server error")
    if mode == "401":
        return sap_error(401, "/IWFND/CM_CONSUMER/101", "Logon failed")
    if mode == "drop":
        request.state.drop_row = True
    return None


async def _change_seq_range(engine, table: Table, skiptoken: Optional[str],
                            deltatoken: Optional[str]) -> tuple[int, int, int]:
    """Return (lower, upper, offset): rows of `table` with change_seq in (lower, upper], starting at row `offset`.

    A skiptoken ("lower-upper-offset") continues a paged request. Otherwise a new request starts at the
    delta token (or 0 for the initial load) and ends at the newest change. Raises ValueError on bad tokens.
    """
    if skiptoken:
        lower_text, upper_text, offset_text = skiptoken.strip("'").split("-")
        return int(lower_text), int(upper_text), int(offset_text)
    lower = decode_token(deltatoken) if deltatoken else 0
    async with engine.connect() as conn:
        newest_query = select(func.coalesce(func.max(table.c.change_seq), 0))
        upper = int((await conn.execute(newest_query)).scalar_one())
    return lower, max(upper, lower), 0


def _odata_item(base_url: str, data: dict, change_seq: int) -> dict:
    """One OData result entry: the SAP line fields plus `__metadata` and ZZ_CHANGE_SEQ."""
    key = (f"RLDNR='0L',RBUKRS='{data['RBUKRS']}',GJAHR='{data['GJAHR']}',"
           f"BELNR='{data['BELNR']}',DOCLN='{data['DOCLN']}'")
    item = {"__metadata": {"id": f"{base_url}({key})", "uri": f"{base_url}({key})",
                           "type": "ZFI_GL_JOURNALENTRY_ODP_SRV.JournalEntryItemType"}}
    item.update(data)
    item["ZZ_CHANGE_SEQ"] = str(change_seq)
    return item


@app.get(GL_SERVICE, dependencies=[Depends(check_auth)])
async def gl_items(
    request: Request,
    top: int = Query(MAX_TOP, alias="$top", ge=1),
    skiptoken: Optional[str] = Query(None, alias="$skiptoken"),
    deltatoken: Optional[str] = Query(None, alias="!deltatoken"),
    inlinecount: Optional[str] = Query(None, alias="$inlinecount"),
    odata_filter: Optional[str] = Query(None, alias="$filter"),
    fmt: Optional[str] = Query(None, alias="$format"),
):
    fault = await apply_fault(request)
    if fault is not None:
        return fault
    top = min(top, MAX_TOP)
    engine = request.app.state.engine
    try:
        lower, upper, offset = await _change_seq_range(engine, acdoca_log, skiptoken, deltatoken)
    except ValueError as exc:
        return sap_error(400, "/IWBEP/CM_MGW_RT/004", str(exc))

    company_filter = _COMPANY_CODE_FILTER.search(odata_filter or "")
    conditions = [acdoca_log.c.change_seq > lower, acdoca_log.c.change_seq <= upper]
    if company_filter:
        conditions.append(acdoca_log.c.rbukrs == company_filter.group(1))
    async with engine.connect() as conn:
        count_query = select(func.count()).select_from(acdoca_log).where(*conditions)
        total = int((await conn.execute(count_query)).scalar_one())
        page_query = (
            select(acdoca_log.c.data, acdoca_log.c.change_seq)
            .where(*conditions)
            .order_by(acdoca_log.c.change_seq, acdoca_log.c.rbukrs, acdoca_log.c.gjahr,
                      acdoca_log.c.belnr, acdoca_log.c.docln)
            .offset(offset)
            .limit(top)
        )
        rows = (await conn.execute(page_query)).all()

    base_url = str(request.base_url).rstrip("/") + GL_SERVICE
    results = [_odata_item(base_url, data, change_seq) for data, change_seq in rows]
    if getattr(request.state, "drop_row", False) and results:
        results.pop()  # simulates a truncated package (ERR-EXT-010)

    page: dict = {"results": results}
    if inlinecount == "allpages":
        page["__count"] = str(total)
    if offset + len(rows) < total:
        page["__next"] = f"{base_url}?$skiptoken='{lower}-{upper}-{offset + len(rows)}'"
    else:
        page["__delta"] = f"{base_url}?!deltatoken='{encode_token(upper)}'"
    return {"d": page}


@app.get(RECON_SERVICE, dependencies=[Depends(check_auth)])
async def document_totals(
    request: Request,
    from_token: Optional[str] = Query(None, alias="fromToken"),
    to_token: str = Query(..., alias="toToken"),
):
    """Custom control service (sim): per-document line count and debit/credit totals of the delta range
    (from, to], using the newest version of each line inside the range. The Reconciliation Service
    compares these totals with FinSight."""
    lower = decode_token(from_token) if from_token else 0
    upper = decode_token(to_token)
    async with request.app.state.engine.connect() as conn:
        rows = (await conn.execute(
            text(
                """
                SELECT DISTINCT ON (rbukrs, gjahr, belnr, docln) rbukrs, gjahr, belnr, docln, data
                  FROM acdoca_log
                 WHERE change_seq > :lo AND change_seq <= :hi
                 ORDER BY rbukrs, gjahr, belnr, docln, change_seq DESC
                """
            ),
            {"lo": lower, "hi": upper},
        )).all()
    documents: dict[tuple, dict] = {}
    for row in rows:
        document_key = (row.rbukrs, row.gjahr, row.belnr)
        document = documents.setdefault(document_key, {
            "RBUKRS": row.rbukrs, "GJAHR": row.gjahr, "BELNR": row.belnr,
            "LineCount": 0, "DebitHSL": Decimal("0"), "CreditHSL": Decimal("0"),
        })
        document["LineCount"] += 1
        amount = Decimal(row.data["HSL"])
        if row.data["DRCRK"] == "S":  # S = debit, H = credit
            document["DebitHSL"] += abs(amount)
        else:
            document["CreditHSL"] += abs(amount)
    results = [
        {**document, "DebitHSL": f"{document['DebitHSL']:.2f}", "CreditHSL": f"{document['CreditHSL']:.2f}"}
        for document in documents.values()
    ]
    return {"d": {"results": results, "__count": str(len(results))}}


# SRC-002 to SRC-012: one read endpoint per source, registered from sources.SOURCES

def _source_item(base_url: str, source: Source, entity_key: str, data: dict) -> dict:
    """One OData result entry: `__metadata` plus the record fields."""
    uri = f"{base_url}({entity_key})"
    return {"__metadata": {"id": uri, "uri": uri, "type": source.entity_type}, **data}


def _register_source(source: Source) -> None:
    """Add the GET endpoint of one source. Delta sources page through change_seq ranges like the GL
    endpoint; the full source (SRC-011) pages through its current rows in key order."""
    table = source.table
    company_filter = re.compile(rf"\b{source.company_field} eq '([A-Z0-9]{{4}})'")

    async def read_items(
        request: Request,
        top: int = Query(MAX_TOP, alias="$top", ge=1),
        skiptoken: Optional[str] = Query(None, alias="$skiptoken"),
        deltatoken: Optional[str] = Query(None, alias="!deltatoken"),
        inlinecount: Optional[str] = Query(None, alias="$inlinecount"),
        odata_filter: Optional[str] = Query(None, alias="$filter"),
        fmt: Optional[str] = Query(None, alias="$format"),
    ):
        fault = await apply_fault(request)
        if fault is not None:
            return fault
        top = min(top, MAX_TOP)
        engine = request.app.state.engine
        conditions = []
        if source.delta:
            try:
                lower, upper, offset = await _change_seq_range(engine, table, skiptoken, deltatoken)
            except ValueError as exc:
                return sap_error(400, "/IWBEP/CM_MGW_RT/004", f"bad token: {exc}")
            conditions += [table.c.change_seq > lower, table.c.change_seq <= upper]
            order = (table.c.change_seq, table.c.id)
        else:
            if deltatoken:
                return sap_error(400, "/IWBEP/CM_MGW_RT/004",
                                 f"{source.source_id} is a full extraction; delta tokens are not supported")
            try:
                offset = int(skiptoken.strip("'")) if skiptoken else 0
            except ValueError:
                return sap_error(400, "/IWBEP/CM_MGW_RT/004", f"bad skip token {skiptoken!r}")
            order = (table.c.entity_key,)
        company = company_filter.search(odata_filter or "")
        if company:
            conditions.append(table.c.bukrs == company.group(1))

        async with engine.connect() as conn:
            count_query = select(func.count()).select_from(table)
            page_query = select(table.c.entity_key, table.c.data).order_by(*order).offset(offset).limit(top)
            if conditions:
                count_query, page_query = count_query.where(*conditions), page_query.where(*conditions)
            total = int((await conn.execute(count_query)).scalar_one())
            rows = (await conn.execute(page_query)).all()

        base_url = str(request.base_url).rstrip("/") + source.path
        results = [_source_item(base_url, source, entity_key, data) for entity_key, data in rows]
        if getattr(request.state, "drop_row", False) and results:
            results.pop()  # simulates a truncated package (ERR-EXT-010)
        page: dict = {"results": results}
        if inlinecount == "allpages":
            page["__count"] = str(total)
        next_offset = offset + len(rows)
        if next_offset < total:
            token = f"{lower}-{upper}-{next_offset}" if source.delta else str(next_offset)
            page["__next"] = f"{base_url}?$skiptoken='{token}'"
        elif source.delta:
            page["__delta"] = f"{base_url}?!deltatoken='{encode_token(upper)}'"
        return {"d": page}

    app.add_api_route(source.path, read_items, methods=["GET"], dependencies=[Depends(check_auth)],
                      name=f"{source.name}_items", summary=f"{source.source_id} {source.title}")


for _source in SOURCES.values():
    _register_source(_source)


# Simulation controls

class GenerateRequest(BaseModel):
    count: int = Field(10, ge=0, le=100000)
    bad_ratio: float = Field(0.0, ge=0, le=1)
    bad_count: Optional[int] = Field(None, ge=0)
    bad_kinds: Optional[list[str]] = None
    special_ratio: float = Field(0.05, ge=0, le=1)
    reversal_ratio: float = Field(0.0, ge=0, le=1)
    fx_ratio: float = Field(0.1, ge=0, le=1)
    company_codes: Optional[list[str]] = None
    seed: Optional[int] = None


async def _next_document_number(conn, company_code: str, fiscal_year: int) -> int:
    """Take the next document number for a company code and year (numbers start at 100000001)."""
    result = await conn.execute(
        text(
            """
            INSERT INTO number_ranges (rbukrs, gjahr, next_number) VALUES (:b, :g, 100000002)
            ON CONFLICT (rbukrs, gjahr) DO UPDATE SET next_number = number_ranges.next_number + 1
            RETURNING next_number - 1
            """
        ),
        {"b": company_code, "g": f"{fiscal_year:04d}"},
    )
    return int(result.scalar_one())


async def _insert_lines(conn, lines: list[dict]) -> int:
    """Store lines under one new change sequence number and return that number."""
    change_seq = int((await conn.execute(text("SELECT nextval('acdoca_change_seq')"))).scalar_one())
    await conn.execute(
        acdoca_log.insert(),
        [{"change_seq": change_seq, "rbukrs": line["RBUKRS"], "gjahr": line["GJAHR"], "belnr": line["BELNR"],
          "docln": line["DOCLN"], "data": line} for line in lines],
    )
    return change_seq


def _pick_template(rng: random.Random, bad_kind: Optional[str]) -> str:
    """Choose a document template that can carry the requested defect."""
    if bad_kind in ("missing_cost_centre", "unknown_cost_centre", "unknown_account"):
        return rng.choice(("vendor_invoice", "general_journal"))
    if bad_kind == "gst_mix":
        return "vendor_invoice"
    return rng.choice(gen.TEMPLATES)


async def _post_document(conn, rng: random.Random, req: GenerateRequest, company_code: str,
                         bad_kind: Optional[str], today: date, timestamp: str) -> dict:
    """Generate and store one document; return its summary for the /admin/generate response."""
    # Keep the random calls in this order so the same seed gives the same documents.
    template = _pick_template(rng, bad_kind)
    special = bad_kind is None and template == "general_journal" and rng.random() < req.special_ratio * 4
    posting_date, document_date, fiscal_year, period = gen.plan_dates(rng, today, bad_kind or "", special)
    document_number = await _next_document_number(conn, company_code, fiscal_year)
    header = gen.header_for(rng, company_code, fiscal_year, document_number, template, posting_date,
                            document_date, period, fx=rng.random() < req.fx_ratio)
    lines = gen.build_document(rng, header, template, bad_kind=bad_kind,
                               inter_state=rng.random() < 0.3, timestamp=timestamp)
    await _insert_lines(conn, lines)
    return {"documentKey": f"{company_code}-{fiscal_year}-{document_number}", "template": template,
            "badKind": bad_kind, "expectedRule": gen.BAD_KINDS.get(bad_kind or ""),
            "specialPeriod": period if period > 12 else None, "lines": len(lines)}


async def _post_reversals(conn, rng: random.Random, reversal_count: int, today: date,
                          timestamp: str) -> list[dict]:
    """Reverse up to `reversal_count` random general journal documents that are not reversed yet."""
    candidates = (await conn.execute(text(
        """
        SELECT rbukrs, gjahr, belnr FROM (
            SELECT DISTINCT ON (rbukrs, gjahr, belnr, docln) rbukrs, gjahr, belnr, data
              FROM acdoca_log ORDER BY rbukrs, gjahr, belnr, docln, change_seq DESC) cur
         GROUP BY rbukrs, gjahr, belnr
        HAVING bool_and(data->>'XREVERSED' = '' AND data->>'XREVERSING' = '')
           AND bool_and(data->>'BLART' = 'SA')
        """
    ))).all()
    created = []
    for candidate in rng.sample(candidates, min(reversal_count, len(candidates))):
        current_lines = (await conn.execute(text(
            """
            SELECT DISTINCT ON (docln) data FROM acdoca_log
             WHERE rbukrs = :b AND gjahr = :g AND belnr = :n ORDER BY docln, change_seq DESC
            """
        ), {"b": candidate.rbukrs, "g": candidate.gjahr, "n": candidate.belnr})).scalars().all()
        fiscal_year, _ = gen.fiscal_year_and_period(today)
        new_number = await _next_document_number(conn, candidate.rbukrs, fiscal_year)
        reversing_lines, updated_originals = gen.build_reversal(
            list(current_lines), new_number, today, timestamp)
        await _insert_lines(conn, reversing_lines)
        await _insert_lines(conn, updated_originals)
        created.append({"documentKey": f"{candidate.rbukrs}-{fiscal_year}-{new_number}",
                        "template": "reversal",
                        "reverses": f"{candidate.rbukrs}-{candidate.gjahr}-{int(candidate.belnr)}",
                        "badKind": None, "lines": len(reversing_lines)})
    return created


@app.post("/admin/generate")
async def generate(req: GenerateRequest, request: Request):
    """Simulate users posting in SAP: creates `count` documents (plus reversals)."""
    rng = random.Random(req.seed)
    company_codes = req.company_codes or list(gen.COMPANY_CODES)
    kinds = req.bad_kinds or list(gen.BAD_KINDS)
    unknown = [kind for kind in kinds if kind not in gen.BAD_KINDS]
    if unknown:
        raise HTTPException(422, f"unknown bad_kinds {unknown}; allowed {list(gen.BAD_KINDS)}")
    bad_total = req.bad_count if req.bad_count is not None else round(req.count * req.bad_ratio)
    bad_total = min(bad_total, req.count)
    bad_indexes = set(rng.sample(range(req.count), bad_total)) if bad_total else set()
    today = today_ist()
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    created: list[dict] = []

    async with request.app.state.gen_lock, request.app.state.engine.begin() as conn:
        for i in range(req.count):
            company_code = rng.choice(company_codes)
            bad_kind = rng.choice(kinds) if i in bad_indexes else None
            created.append(await _post_document(conn, rng, req, company_code, bad_kind, today, timestamp))

        reversal_count = round(req.count * req.reversal_ratio)
        if reversal_count:
            created.extend(await _post_reversals(conn, rng, reversal_count, today, timestamp))
    return {"created": len(created), "bad": bad_total, "documents": created}


class SourceGenerateRequest(BaseModel):
    sources: Optional[list[str]] = Field(None, description="ids (SRC-007) or names (po); default all 11")
    count: int = Field(10, ge=0, le=10000, description="business events per source")
    company_codes: Optional[list[str]] = None
    seed: Optional[int] = None


async def _current_image(conn, source: Source) -> list[dict]:
    """Newest version of every record of a source."""
    table = source.table
    if source.delta:
        query = text(f'SELECT DISTINCT ON (entity_key) data FROM "{table.name}" '
                     "ORDER BY entity_key, change_seq DESC")
    else:
        query = select(table.c.data).order_by(table.c.entity_key)
    return list((await conn.execute(query)).scalars().all())


async def _store(conn, source: Source, records: list[dict]) -> None:
    """Store one group of records: under one new change_seq for delta sources, as upserts for SRC-011."""
    table = source.table
    rows = [{"entity_key": source.entity_key(record), "bukrs": record[source.company_field], "data": record}
            for record in records]
    if not source.delta:
        statement = pg_insert(table).values(rows)
        await conn.execute(statement.on_conflict_do_update(
            index_elements=[table.c.entity_key],
            set_={"bukrs": statement.excluded.bukrs, "data": statement.excluded.data}))
        return
    change_seq = int((await conn.execute(text(f"SELECT nextval('{table.name}_change_seq')"))).scalar_one())
    await conn.execute(table.insert(), [{**row, "change_seq": change_seq} for row in rows])


@app.post("/admin/sources/generate")
async def generate_sources(req: SourceGenerateRequest, request: Request):
    """Simulate business activity for SRC-002 to SRC-012. Master data and period values that are missing
    (cost centres, stock, asset depreciation, budget) are loaded first, then `count` events per source."""
    selected: list[Source] = []
    for name in req.sources or list(SOURCES):
        source = find_source(name)
        if source is None:
            allowed = [f"{item.source_id}/{item.name}" for item in SOURCES.values()]
            raise HTTPException(422, f"unknown source {name!r}; allowed {allowed}")
        selected.append(source)
    company_codes = req.company_codes or list(gen.COMPANY_CODES)
    unknown = [code for code in company_codes if code not in gen.COMPANY_CODES]
    if unknown:
        raise HTTPException(422, f"unknown company_codes {unknown}; allowed {list(gen.COMPANY_CODES)}")
    context = GenContext(rng=random.Random(req.seed), today=today_ist(),
                         timestamp=datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S"),
                         company_codes=company_codes)
    summary: dict[str, dict] = {}
    async with request.app.state.gen_lock, request.app.state.engine.begin() as conn:
        for source in SOURCES.values():  # registry order, so a seed always gives the same data
            if source not in selected:
                continue
            current = await _current_image(conn, source)
            known = {source.entity_key(record) for record in current}
            groups = source.generate(context, current, req.count)
            created = 0
            for group in groups:
                await _store(conn, source, group)
                for record in group:
                    key = source.entity_key(record)
                    created += key not in known
                    known.add(key)
            records = sum(len(group) for group in groups)
            summary[source.source_id] = {"name": source.name, "table": source.table.name, "events": len(groups),
                                         "records": records, "created": created, "changed": records - created}
    return {"sources": summary}


class FaultRequest(BaseModel):
    mode: str = Field(..., pattern="^(timeout|503|500|401|drop)$")
    count: int = Field(1, ge=1)
    skip: int = Field(0, ge=0, description="let this many requests succeed first (mid-batch failure)")
    delay: float = Field(65.0, ge=0, description="seconds to hang for mode=timeout")


@app.post("/admin/faults")
async def set_fault(req: FaultRequest, request: Request):
    faults = request.app.state.faults
    faults.mode, faults.remaining, faults.skip, faults.delay = req.mode, req.count, req.skip, req.delay
    return {"mode": faults.mode, "remaining": faults.remaining, "skip": faults.skip}


@app.delete("/admin/faults")
async def clear_faults(request: Request):
    request.app.state.faults.__init__()  # back to "no fault"
    return {"mode": None}


@app.get("/admin/stats")
async def stats(request: Request):
    async with request.app.state.engine.connect() as conn:
        summary = (await conn.execute(text(
            "SELECT count(*) AS rows, count(DISTINCT (rbukrs, gjahr, belnr)) AS docs, "
            "coalesce(max(change_seq), 0) AS max_seq FROM acdoca_log"
        ))).one()
        sources = {}
        for source in SOURCES.values():
            table = source.table
            if source.delta:
                row = (await conn.execute(select(
                    func.count(), func.count(func.distinct(table.c.entity_key)),
                    func.coalesce(func.max(table.c.change_seq), 0)))).one()
                sources[source.source_id] = {"name": source.name, "table": table.name, "rows": row[0],
                                             "records": row[1], "currentToken": encode_token(int(row[2]))}
            else:
                rows = (await conn.execute(select(func.count()).select_from(table))).scalar_one()
                sources[source.source_id] = {"name": source.name, "table": table.name, "rows": rows,
                                             "records": rows, "currentToken": None}
    return {"rows": summary.rows, "documents": summary.docs, "maxChangeSeq": summary.max_seq,
            "currentToken": encode_token(int(summary.max_seq)), "sources": sources}


@app.post("/admin/reset")
async def reset(request: Request):
    await truncate_all(request.app.state.engine, metadata)
    async with request.app.state.engine.begin() as conn:
        for sequence in metadata._sequences.values():
            await conn.exec_driver_sql(f'ALTER SEQUENCE "{sequence.name}" RESTART WITH 1')
    request.app.state.faults.__init__()
    return {"reset": True}
