"""Data quality rules for the GL domain, with the IDs, error codes and actions of D5
(docs/D5_Reconciliation_and_Data_Quality_v1.md). Rules run on one SAP document (all its lines).

Actions:  BLOCK = quarantine the whole document in the business exception queue (beq.gl.v1);
          DLQ   = configuration problem, park in dlq.gl.v1 (DQ-021, no tenant);
          WARN  = load the record and log the finding;
          FIX   = the rule corrected the value (DQ-006 typo table) and logged it.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from sim.common.reference_data import (
    COA, COMPANY_CODES, COST_CENTRES, CURRENCY_TYPOS, GST_KTOSL, ISO_4217, PROFIT_CENTRES,
)
from sim.common.transforms import TransformationError, fiscal_period_to_calendar, sap_date_to_iso

AMOUNT_LIMIT = Decimal("999999999.99")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass
class Finding:
    rule: str
    error_code: str
    action: str  # BLOCK / DLQ / WARN / FIX
    message: str
    field: str | None = None
    line: str | None = None
    value: str | None = None

    def as_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}


def _alpha_out(v: str) -> str:
    v = (v or "").strip()
    return (v.lstrip("0") or "0") if v else ""


def _parse_date(v: str) -> date | None:
    try:
        iso = sap_date_to_iso(v)
    except TransformationError:
        return None
    return date.fromisoformat(iso) if iso else None


def _dec(v) -> Decimal | None:
    try:
        return Decimal(str(v))
    except (InvalidOperation, TypeError):
        return None


def apply_fixes(lines: list[dict]) -> list[Finding]:
    """DQ-006 fix step: UPPER(TRIM(currency)) and the typo table (RS -> INR). Mutates lines."""
    found: list[Finding] = []
    for ln in lines:
        for f in ("RHCUR", "RWCUR", "RKCUR"):
            raw = ln.get(f) or ""
            v = raw.strip().upper()
            v = CURRENCY_TYPOS.get(v, v)
            if v != raw:
                found.append(Finding("DQ-006", "ERR-MAP-004", "FIX", f"{f} corrected {raw!r} -> {v!r}",
                                     f, ln.get("BUZEI"), raw))
                ln[f] = v
        txt = ln.get("SGTXT") or ""
        clean = unicodedata.normalize("NFC", _CONTROL_CHARS.sub(" ", txt))
        if clean != txt:
            found.append(Finding("DQ-039", "ERR-MAP-023", "WARN", "SGTXT cleaned (control characters / NFC)",
                                 "SGTXT", ln.get("BUZEI")))
            ln["SGTXT"] = clean
    return found


def check_document(lines: list[dict], today: date) -> list[Finding]:
    """Run all GL rules. `today` is the IST calendar date (DQ-015)."""
    out: list[Finding] = []
    if not lines:
        return [Finding("DQ-001", "ERR-MAP-001", "BLOCK", "document has no lines")]
    head = lines[0]

    # DQ-021 company code routable (checked first: without a tenant nothing else matters)
    if head.get("RBUKRS") not in COMPANY_CODES:
        return [Finding("DQ-021", "ERR-MAP-008", "DLQ", "company code has no FinSight tenant mapping",
                        "RBUKRS", value=head.get("RBUKRS"))]

    for ln in lines:
        item = ln.get("BUZEI") or ln.get("DOCLN")
        # DQ-001 business key present
        for f in ("RBUKRS", "GJAHR", "BELNR"):
            if not (ln.get(f) or "").strip():
                out.append(Finding("DQ-001", "ERR-MAP-001", "BLOCK", f"{f} is empty", f, item))
        if not ((ln.get("BUZEI") or "").strip() or (ln.get("DOCLN") or "").strip()):
            out.append(Finding("DQ-001", "ERR-MAP-001", "BLOCK", "BUZEI and DOCLN are empty", "BUZEI", item))
        # DQ-002 mandatory dates, DQ-005 valid date
        for f in ("BUDAT", "BLDAT"):
            v = (ln.get(f) or "").strip()
            if v in ("", "00000000"):
                out.append(Finding("DQ-002", "ERR-MAP-001", "BLOCK", f"{f} is empty", f, item, v))
                continue
            d = _parse_date(v)
            if d is None or not date(2000, 1, 1) <= d <= date(2099, 12, 31):
                out.append(Finding("DQ-005", "ERR-MAP-002", "BLOCK", f"{f} is not a valid date", f, item, v))
        # DQ-003 amounts present, DQ-012 range
        for f in ("HSL", "WSL", "KSL"):
            a = _dec(ln.get(f))
            if a is None or (ln.get(f) or "").strip() == "":
                out.append(Finding("DQ-003", "ERR-MAP-001", "BLOCK", f"{f} is missing or not numeric", f, item,
                                   str(ln.get(f))))
            elif abs(a) > AMOUNT_LIMIT:
                out.append(Finding("DQ-012", "ERR-MAP-011", "BLOCK", f"{f} outside amount range", f, item, str(a)))
        # DQ-006 currency ISO 4217 (after fixes)
        for f in ("RHCUR", "RWCUR", "RKCUR"):
            if ln.get(f) not in ISO_4217:
                out.append(Finding("DQ-006", "ERR-MAP-004", "BLOCK", f"{f} is not ISO 4217", f, item, ln.get(f)))
        # DQ-013 fiscal period range
        try:
            poper = int(ln.get("POPER"))
        except (TypeError, ValueError):
            poper = -1
        if not 1 <= poper <= 16:
            out.append(Finding("DQ-013", "ERR-MAP-012", "BLOCK", "POPER outside 001-016", "POPER", item, ln.get("POPER")))
        # DQ-023 sign matches debit/credit
        hsl = _dec(ln.get("HSL"))
        if hsl is not None and ln.get("XNEGP") != "X":
            if ln.get("DRCRK") == "S" and hsl < 0 or ln.get("DRCRK") == "H" and hsl > 0:
                out.append(Finding("DQ-023", "ERR-MAP-010", "BLOCK", "sign of HSL does not match DRCRK", "HSL", item,
                                   f"{ln.get('DRCRK')} {hsl}"))
            if ln.get("DRCRK") not in ("S", "H"):
                out.append(Finding("DQ-023", "ERR-MAP-010", "BLOCK", "DRCRK must be S or H", "DRCRK", item,
                                   ln.get("DRCRK")))
        # DQ-017 GL account mapped
        acct = _alpha_out(ln.get("RACCT"))
        if acct not in COA:
            out.append(Finding("DQ-017", "ERR-MAP-009", "BLOCK", "GL account not in chart of accounts mapping",
                               "RACCT", item, ln.get("RACCT")))
        budat = _parse_date(ln.get("BUDAT") or "")
        # DQ-018 cost centre valid on date; expense accounts need one (CO account assignment)
        kostl = _alpha_out(ln.get("KOSTL"))
        if kostl:
            validity = COST_CENTRES.get(kostl)
            if validity is None or (budat and not validity[0] <= budat <= validity[1]):
                out.append(Finding("DQ-018", "ERR-MAP-003", "BLOCK", "cost centre not found or not valid on posting date",
                                   "KOSTL", item, ln.get("KOSTL")))
        elif COA.get(acct, ("",))[0] == "EXPENSE":
            out.append(Finding("DQ-018", "ERR-MAP-003", "BLOCK", "expense account posted without cost centre",
                               "KOSTL", item))
        # DQ-019 profit centre
        prctr = _alpha_out(ln.get("PRCTR"))
        if prctr and prctr not in PROFIT_CENTRES:
            out.append(Finding("DQ-019", "ERR-MAP-013", "BLOCK", "profit centre not found", "PRCTR", item, ln.get("PRCTR")))

    # Header-level rules (use the first line; BKPF fields repeat on every line)
    budat = _parse_date(head.get("BUDAT") or "")
    bldat = _parse_date(head.get("BLDAT") or "")
    try:
        gjahr, poper = int(head.get("GJAHR")), int(head.get("POPER"))
    except (TypeError, ValueError):
        gjahr, poper = 0, 0
    if budat and gjahr:
        fy_start, fy_end = date(gjahr, 4, 1), date(gjahr + 1, 3, 31)
        # DQ-014 posting date within fiscal year +/- 1 month
        if not fy_start - timedelta(days=31) <= budat <= fy_end + timedelta(days=31):
            out.append(Finding("DQ-014", "ERR-MAP-012", "BLOCK", "posting date outside fiscal year +/- 1 month",
                               "BUDAT", value=head.get("BUDAT")))
        # DQ-015 no future posting date
        if budat > today:
            out.append(Finding("DQ-015", "ERR-MAP-020", "BLOCK", "posting date is in the future", "BUDAT",
                               value=head.get("BUDAT")))
        # DQ-024 period vs calendar consistency
        if 1 <= poper <= 12:
            fp = fiscal_period_to_calendar(gjahr, poper)
            if (fp.calendarYear, fp.calendarMonth) != (budat.year, budat.month):
                out.append(Finding("DQ-024", "ERR-MAP-012", "BLOCK", "POPER does not match posting date month",
                                   "POPER", value=f"{poper} vs {budat.isoformat()}"))
    # DQ-016 document date plausible
    if budat and bldat and bldat > budat + timedelta(days=30):
        out.append(Finding("DQ-016", "ERR-MAP-020", "BLOCK", "document date more than 30 days after posting date",
                           "BLDAT", value=head.get("BLDAT")))

    # DQ-022 document balanced (HSL and KSL)
    for f in ("HSL", "KSL"):
        vals = [_dec(ln.get(f)) for ln in lines]
        if all(v is not None for v in vals) and sum(vals) != 0:
            out.append(Finding("DQ-022", "ERR-MAP-010", "BLOCK", f"document not balanced: sum {f} = {sum(vals)}", f,
                               value=str(sum(vals))))

    # DQ-025 GST component structure, DQ-026 GST ties to tax lines
    comps = {c: _dec(head.get(f"ZZ_{c.upper()}_HSL") or "0") or Decimal(0)
             for c in ("cgst", "sgst", "igst", "utgst", "cess")}
    if any(v < 0 for v in comps.values()) or (comps["igst"] > 0 and comps["cgst"] + comps["sgst"] + comps["utgst"] > 0) \
            or (comps["sgst"] > 0 and comps["utgst"] > 0) \
            or abs(comps["cgst"] - (comps["sgst"] + comps["utgst"])) > Decimal("0.01"):
        out.append(Finding("DQ-025", "ERR-MAP-015", "BLOCK", "inconsistent GST components",
                           value=", ".join(f"{k}={v}" for k, v in comps.items())))
    tax_lines = sum((abs(_dec(ln.get("HSL")) or 0) for ln in lines if ln.get("KTOSL") in GST_KTOSL), Decimal(0))
    if tax_lines != sum(comps.values()):
        out.append(Finding("DQ-026", "ERR-MAP-015", "BLOCK", "GST components do not tie to tax lines",
                           value=f"components {sum(comps.values())} vs tax lines {tax_lines}"))
    return out


def route(findings: list[Finding]) -> str:
    """LOAD, BEQ (business exception queue) or DLQ."""
    actions = {f.action for f in findings}
    if "DLQ" in actions:
        return "DLQ"
    if "BLOCK" in actions:
        return "BEQ"
    return "LOAD"
