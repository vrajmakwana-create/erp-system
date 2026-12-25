"""Mock SAP S/4HANA Gateway exposing SRC-001 (ODP-based OData for ZI_JOURNALENTRYITEM_ODP).

Run:  uvicorn sim.mock_sap.app:app --port 8001

OData behaviour (api/API_SAP_Source.yaml, SRC-001):
- first call without a token = initial load; later calls pass `!deltatoken='<token>'`;
- pages of `$top` rows (max 50,000), `__next` carries `$skiptoken`, the last page carries `__delta`;
- `$inlinecount=allpages` returns `__count` for the whole request so the client can check integrity.
Simulation controls under /admin (not part of SAP): generate postings, inject faults, reset.
"""
from __future__ import annotations

import asyncio
import random
import re
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text

from sim.common.config import get_settings
from sim.common.db import make_engine, truncate_all
from sim.common.time_windows import today_ist
from sim.mock_sap import generator as gen
from sim.mock_sap.models import acdoca_log, metadata

BASE = "/sap/opu/odata/sap"
GL_SERVICE = f"{BASE}/ZFI_GL_JOURNALENTRY_ODP_SRV/FactsOfJournalEntryItem"
RECON_SERVICE = f"{BASE}/ZFI_GL_RECON_SRV/DocumentTotals"
MAX_TOP = 50000

security = HTTPBasic(auto_error=False)


class FaultState:
    def __init__(self) -> None:
        self.mode: Optional[str] = None
        self.remaining = 0
        self.skip = 0
        self.delay = 65.0

    def take(self) -> Optional[str]:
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


app = FastAPI(title="Mock SAP S/4HANA (SRC-001)", lifespan=lifespan)


def sap_error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": {"lang": "en", "value": message}}},
    )


def check_auth(creds: Optional[HTTPBasicCredentials] = Depends(security)) -> None:
    s = get_settings()
    ok = creds is not None and secrets.compare_digest(creds.username, s.sap_user) and secrets.compare_digest(
        creds.password, s.sap_password
    )
    if not ok:
        raise HTTPException(status_code=401, detail="Logon failed for technical user",
                            headers={"WWW-Authenticate": 'Basic realm="SAP NetWeaver"'})


def encode_token(seq: int) -> str:
    return f"D{seq:012d}"


def decode_token(token: str) -> int:
    t = token.strip().strip("'")
    if not re.fullmatch(r"D\d{12}", t):
        raise ValueError(f"unknown delta token {token!r}")
    return int(t[1:])


async def apply_fault(request: Request) -> Optional[JSONResponse]:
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


_FILTER_BUKRS = re.compile(r"RBUKRS eq '([A-Z0-9]{4})'")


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
        if skiptoken:
            lower_s, upper_s, offset_s = skiptoken.strip("'").split("-")
            lower, upper, offset = int(lower_s), int(upper_s), int(offset_s)
        else:
            lower = decode_token(deltatoken) if deltatoken else 0
            offset = 0
            async with engine.connect() as conn:
                upper = int((await conn.execute(select(func.coalesce(func.max(acdoca_log.c.change_seq), 0)))).scalar_one())
            upper = max(upper, lower)
    except ValueError as exc:
        return sap_error(400, "/IWBEP/CM_MGW_RT/004", str(exc))

    m = _FILTER_BUKRS.search(odata_filter or "")
    cond = [acdoca_log.c.change_seq > lower, acdoca_log.c.change_seq <= upper]
    if m:
        cond.append(acdoca_log.c.rbukrs == m.group(1))
    async with engine.connect() as conn:
        total = int((await conn.execute(select(func.count()).select_from(acdoca_log).where(*cond))).scalar_one())
        rows = (await conn.execute(
            select(acdoca_log.c.data, acdoca_log.c.change_seq).where(*cond)
            .order_by(acdoca_log.c.change_seq, acdoca_log.c.rbukrs, acdoca_log.c.gjahr,
                      acdoca_log.c.belnr, acdoca_log.c.docln)
            .offset(offset).limit(top)
        )).all()

    base_url = str(request.base_url).rstrip("/") + GL_SERVICE
    results = []
    for data, seq in rows:
        key = (f"RLDNR='0L',RBUKRS='{data['RBUKRS']}',GJAHR='{data['GJAHR']}',"
               f"BELNR='{data['BELNR']}',DOCLN='{data['DOCLN']}'")
        item = {"__metadata": {"id": f"{base_url}({key})", "uri": f"{base_url}({key})",
                               "type": "ZFI_GL_JOURNALENTRY_ODP_SRV.JournalEntryItemType"}}
        item.update(data)
        item["ZZ_CHANGE_SEQ"] = str(seq)
        results.append(item)
    if getattr(request.state, "drop_row", False) and results:
        results.pop()  # simulates a truncated package (ERR-EXT-010)

    d: dict = {"results": results}
    if inlinecount == "allpages":
        d["__count"] = str(total)
    if offset + len(rows) < total:
        d["__next"] = f"{base_url}?$skiptoken='{lower}-{upper}-{offset + len(rows)}'"
    else:
        d["__delta"] = f"{base_url}?!deltatoken='{encode_token(upper)}'"
    return {"d": d}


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
    docs: dict[tuple, dict] = {}
    for r in rows:
        k = (r.rbukrs, r.gjahr, r.belnr)
        doc = docs.setdefault(k, {"RBUKRS": r.rbukrs, "GJAHR": r.gjahr, "BELNR": r.belnr,
                                  "LineCount": 0, "DebitHSL": Decimal("0"), "CreditHSL": Decimal("0")})
        doc["LineCount"] += 1
        hsl = Decimal(r.data["HSL"])
        if r.data["DRCRK"] == "S":
            doc["DebitHSL"] += abs(hsl)
        else:
            doc["CreditHSL"] += abs(hsl)
    out = [{**d, "DebitHSL": f"{d['DebitHSL']:.2f}", "CreditHSL": f"{d['CreditHSL']:.2f}"} for d in docs.values()]
    return {"d": {"results": out, "__count": str(len(out))}}


# ----------------------------------------------------------------------------- simulation controls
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


async def _next_belnr(conn, bukrs: str, gjahr: int) -> int:
    r = await conn.execute(
        text(
            """
            INSERT INTO number_ranges (rbukrs, gjahr, next_number) VALUES (:b, :g, 100000002)
            ON CONFLICT (rbukrs, gjahr) DO UPDATE SET next_number = number_ranges.next_number + 1
            RETURNING next_number - 1
            """
        ),
        {"b": bukrs, "g": f"{gjahr:04d}"},
    )
    return int(r.scalar_one())


async def _insert_lines(conn, lines: list[dict]) -> int:
    seq = int((await conn.execute(text("SELECT nextval('acdoca_change_seq')"))).scalar_one())
    await conn.execute(
        acdoca_log.insert(),
        [{"change_seq": seq, "rbukrs": ln["RBUKRS"], "gjahr": ln["GJAHR"], "belnr": ln["BELNR"],
          "docln": ln["DOCLN"], "data": ln} for ln in lines],
    )
    return seq


@app.post("/admin/generate")
async def generate(req: GenerateRequest, request: Request):
    """Simulate users posting in SAP: creates `count` documents (plus reversals)."""
    rng = random.Random(req.seed)
    ccs = req.company_codes or list(gen.COMPANY_CODES)
    kinds = req.bad_kinds or list(gen.BAD_KINDS)
    unknown = [k for k in kinds if k not in gen.BAD_KINDS]
    if unknown:
        raise HTTPException(422, f"unknown bad_kinds {unknown}; allowed {list(gen.BAD_KINDS)}")
    n_bad = req.bad_count if req.bad_count is not None else round(req.count * req.bad_ratio)
    n_bad = min(n_bad, req.count)
    bad_idx = set(rng.sample(range(req.count), n_bad)) if n_bad else set()
    today = today_ist()
    now_ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    created: list[dict] = []

    async with request.app.state.gen_lock, request.app.state.engine.begin() as conn:
        for i in range(req.count):
            bukrs = rng.choice(ccs)
            bad_kind = rng.choice(kinds) if i in bad_idx else None
            if bad_kind in ("missing_cost_centre", "unknown_cost_centre", "unknown_account"):
                template = rng.choice(("vendor_invoice", "general_journal"))
            elif bad_kind == "gst_mix":
                template = "vendor_invoice"
            else:
                template = rng.choice(gen.TEMPLATES)
            special = bad_kind is None and template == "general_journal" and rng.random() < req.special_ratio * 4
            budat, bldat, gjahr, poper = gen.plan_dates(rng, today, bad_kind or "", special)
            belnr = await _next_belnr(conn, bukrs, gjahr)
            header = gen.header_for(rng, bukrs, gjahr, belnr, template, budat, bldat, poper,
                                    fx=rng.random() < req.fx_ratio)
            lines = gen.build_document(rng, header, template, bad_kind=bad_kind,
                                       inter_state=rng.random() < 0.3, timestamp=now_ts)
            await _insert_lines(conn, lines)
            created.append({"documentKey": f"{bukrs}-{gjahr}-{belnr}", "template": template,
                            "badKind": bad_kind, "expectedRule": gen.BAD_KINDS.get(bad_kind or ""),
                            "specialPeriod": poper if poper > 12 else None, "lines": len(lines)})

        n_rev = round(req.count * req.reversal_ratio)
        if n_rev:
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
            for c in rng.sample(candidates, min(n_rev, len(candidates))):
                cur = (await conn.execute(text(
                    """
                    SELECT DISTINCT ON (docln) data FROM acdoca_log
                     WHERE rbukrs = :b AND gjahr = :g AND belnr = :n ORDER BY docln, change_seq DESC
                    """
                ), {"b": c.rbukrs, "g": c.gjahr, "n": c.belnr})).scalars().all()
                gjahr, _ = gen.fiscal_for(today)
                new_belnr = await _next_belnr(conn, c.rbukrs, gjahr)
                rev, upd = gen.build_reversal(list(cur), new_belnr, today, now_ts)
                await _insert_lines(conn, rev)
                await _insert_lines(conn, upd)
                created.append({"documentKey": f"{c.rbukrs}-{gjahr}-{new_belnr}", "template": "reversal",
                                "reverses": f"{c.rbukrs}-{c.gjahr}-{int(c.belnr)}", "badKind": None,
                                "lines": len(rev)})
    return {"created": len(created), "bad": n_bad, "documents": created}


class FaultRequest(BaseModel):
    mode: str = Field(..., pattern="^(timeout|503|500|401|drop)$")
    count: int = Field(1, ge=1)
    skip: int = Field(0, ge=0, description="let this many requests succeed first (mid-batch failure)")
    delay: float = Field(65.0, ge=0, description="seconds to hang for mode=timeout")


@app.post("/admin/faults")
async def set_fault(req: FaultRequest, request: Request):
    f = request.app.state.faults
    f.mode, f.remaining, f.skip, f.delay = req.mode, req.count, req.skip, req.delay
    return {"mode": f.mode, "remaining": f.remaining, "skip": f.skip}


@app.delete("/admin/faults")
async def clear_faults(request: Request):
    request.app.state.faults.__init__()
    return {"mode": None}


@app.get("/admin/stats")
async def stats(request: Request):
    async with request.app.state.engine.connect() as conn:
        r = (await conn.execute(text(
            "SELECT count(*) AS rows, count(DISTINCT (rbukrs, gjahr, belnr)) AS docs, "
            "coalesce(max(change_seq), 0) AS max_seq FROM acdoca_log"
        ))).one()
    return {"rows": r.rows, "documents": r.docs, "maxChangeSeq": r.max_seq,
            "currentToken": encode_token(int(r.max_seq))}


@app.post("/admin/reset")
async def reset(request: Request):
    await truncate_all(request.app.state.engine, metadata)
    async with request.app.state.engine.begin() as conn:
        await conn.execute(text("ALTER SEQUENCE acdoca_change_seq RESTART WITH 1"))
    request.app.state.faults.__init__()
    return {"reset": True}
