"""Data quality rules for the GL domain. The rules run on one SAP document (all its lines).

Every finding carries a rule ID (DQ-*), an error code (ERR-MAP-*) and an action:
    BLOCK  quarantine the whole document in the business exception queue (beq.gl.v1);
    DLQ    configuration problem, park the message in dlq.gl.v1 (DQ-021: no tenant for the company code);
    WARN   load the record and log the finding;
    FIX    the rule corrected the value (DQ-006 currency typo table) and logged it.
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
from sim.common.transforms import TransformationError, alpha_out, fiscal_period_to_calendar, sap_date_to_iso

AMOUNT_LIMIT = Decimal("999999999.99")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_CURRENCY_FIELDS = ("RHCUR", "RWCUR", "RKCUR")  # local, transaction and group currency
_GST_COMPONENTS = ("cgst", "sgst", "igst", "utgst", "cess")


@dataclass
class Finding:
    """One data quality result for a document or one of its lines."""

    rule: str
    error_code: str
    action: str  # BLOCK / DLQ / WARN / FIX
    message: str
    field: str | None = None
    line: str | None = None
    value: str | None = None

    def as_dict(self) -> dict:
        """The finding as a dict, without the fields that are None."""
        return {key: value for key, value in asdict(self).items() if value is not None}


def _parse_date(value: str) -> date | None:
    """SAP date "YYYYMMDD" -> date. Empty or invalid input gives None."""
    try:
        iso = sap_date_to_iso(value)
    except TransformationError:
        return None
    return date.fromisoformat(iso) if iso else None


def _to_decimal(value) -> Decimal | None:
    """Decimal of the value, or None when it is not a number."""
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError):
        return None


def apply_fixes(lines: list[dict]) -> list[Finding]:
    """Correct values that have a known fix, in place, and return a finding for each change.

    DQ-006: currencies are trimmed, upper-cased and looked up in the typo table (RS -> INR).
    DQ-039: control characters in the line text SGTXT are replaced and the text is NFC-normalized.
    """
    found: list[Finding] = []
    for line in lines:
        for field_name in _CURRENCY_FIELDS:
            raw = line.get(field_name) or ""
            fixed = raw.strip().upper()
            fixed = CURRENCY_TYPOS.get(fixed, fixed)
            if fixed != raw:
                message = f"{field_name} corrected {raw!r} -> {fixed!r}"
                found.append(Finding("DQ-006", "ERR-MAP-004", "FIX", message,
                                     field_name, line.get("BUZEI"), raw))
                line[field_name] = fixed
        line_text = line.get("SGTXT") or ""
        clean = unicodedata.normalize("NFC", _CONTROL_CHARS.sub(" ", line_text))
        if clean != line_text:
            found.append(Finding("DQ-039", "ERR-MAP-023", "WARN", "SGTXT cleaned (control characters / NFC)",
                                 "SGTXT", line.get("BUZEI")))
            line["SGTXT"] = clean
    return found


def _check_line(line: dict) -> list[Finding]:
    """Rules that look at one line on its own."""
    out: list[Finding] = []
    item = line.get("BUZEI") or line.get("DOCLN")

    # DQ-001 business key present
    for field_name in ("RBUKRS", "GJAHR", "BELNR"):
        if not (line.get(field_name) or "").strip():
            out.append(Finding("DQ-001", "ERR-MAP-001", "BLOCK", f"{field_name} is empty", field_name, item))
    if not ((line.get("BUZEI") or "").strip() or (line.get("DOCLN") or "").strip()):
        out.append(Finding("DQ-001", "ERR-MAP-001", "BLOCK", "BUZEI and DOCLN are empty", "BUZEI", item))

    # DQ-002 posting and document dates present, DQ-005 valid date
    for field_name in ("BUDAT", "BLDAT"):
        value = (line.get(field_name) or "").strip()
        if value in ("", "00000000"):
            out.append(Finding("DQ-002", "ERR-MAP-001", "BLOCK", f"{field_name} is empty",
                               field_name, item, value))
            continue
        parsed = _parse_date(value)
        if parsed is None or not date(2000, 1, 1) <= parsed <= date(2099, 12, 31):
            out.append(Finding("DQ-005", "ERR-MAP-002", "BLOCK", f"{field_name} is not a valid date",
                               field_name, item, value))

    # DQ-003 amounts present (local, transaction, group currency), DQ-012 within range
    for field_name in ("HSL", "WSL", "KSL"):
        amount = _to_decimal(line.get(field_name))
        if amount is None or (line.get(field_name) or "").strip() == "":
            out.append(Finding("DQ-003", "ERR-MAP-001", "BLOCK", f"{field_name} is missing or not numeric",
                               field_name, item, str(line.get(field_name))))
        elif abs(amount) > AMOUNT_LIMIT:
            out.append(Finding("DQ-012", "ERR-MAP-011", "BLOCK", f"{field_name} outside amount range",
                               field_name, item, str(amount)))

    # DQ-006 currency is ISO 4217 (checked after apply_fixes)
    for field_name in _CURRENCY_FIELDS:
        if line.get(field_name) not in ISO_4217:
            out.append(Finding("DQ-006", "ERR-MAP-004", "BLOCK", f"{field_name} is not ISO 4217",
                               field_name, item, line.get(field_name)))

    # DQ-013 posting period POPER between 1 and 16
    try:
        period = int(line.get("POPER"))
    except (TypeError, ValueError):
        period = -1
    if not 1 <= period <= 16:
        out.append(Finding("DQ-013", "ERR-MAP-012", "BLOCK", "POPER outside 001-016", "POPER", item,
                           line.get("POPER")))

    # DQ-023 sign of the amount matches debit (S) / credit (H); negative postings (XNEGP) are exempt
    amount_lc = _to_decimal(line.get("HSL"))
    debit_credit = line.get("DRCRK")
    if amount_lc is not None and line.get("XNEGP") != "X":
        if debit_credit == "S" and amount_lc < 0 or debit_credit == "H" and amount_lc > 0:
            out.append(Finding("DQ-023", "ERR-MAP-010", "BLOCK", "sign of HSL does not match DRCRK",
                               "HSL", item, f"{debit_credit} {amount_lc}"))
        if debit_credit not in ("S", "H"):
            out.append(Finding("DQ-023", "ERR-MAP-010", "BLOCK", "DRCRK must be S or H", "DRCRK", item,
                               debit_credit))

    # DQ-017 GL account is in the chart of accounts mapping
    account = alpha_out(line.get("RACCT"))
    if account not in COA:
        out.append(Finding("DQ-017", "ERR-MAP-009", "BLOCK", "GL account not in chart of accounts mapping",
                           "RACCT", item, line.get("RACCT")))

    # DQ-018 cost centre valid on the posting date; expense accounts need one (CO account assignment)
    posting_date = _parse_date(line.get("BUDAT") or "")
    cost_centre = alpha_out(line.get("KOSTL"))
    if cost_centre:
        validity = COST_CENTRES.get(cost_centre)
        if validity is None or (posting_date and not validity[0] <= posting_date <= validity[1]):
            out.append(Finding("DQ-018", "ERR-MAP-003", "BLOCK",
                               "cost centre not found or not valid on posting date",
                               "KOSTL", item, line.get("KOSTL")))
    elif COA.get(account, ("",))[0] == "EXPENSE":
        out.append(Finding("DQ-018", "ERR-MAP-003", "BLOCK", "expense account posted without cost centre",
                           "KOSTL", item))

    # DQ-019 profit centre exists
    profit_centre = alpha_out(line.get("PRCTR"))
    if profit_centre and profit_centre not in PROFIT_CENTRES:
        out.append(Finding("DQ-019", "ERR-MAP-013", "BLOCK", "profit centre not found", "PRCTR", item,
                           line.get("PRCTR")))
    return out


def _check_header(head: dict, today: date) -> list[Finding]:
    """Rules on the document header fields (posting date, document date, fiscal year and period)."""
    out: list[Finding] = []
    posting_date = _parse_date(head.get("BUDAT") or "")
    document_date = _parse_date(head.get("BLDAT") or "")
    try:
        fiscal_year, period = int(head.get("GJAHR")), int(head.get("POPER"))
    except (TypeError, ValueError):
        fiscal_year, period = 0, 0

    if posting_date and fiscal_year:
        # Fiscal year variant V3: April to March
        year_start, year_end = date(fiscal_year, 4, 1), date(fiscal_year + 1, 3, 31)
        # DQ-014 posting date within the fiscal year +/- 1 month
        if not year_start - timedelta(days=31) <= posting_date <= year_end + timedelta(days=31):
            out.append(Finding("DQ-014", "ERR-MAP-012", "BLOCK",
                               "posting date outside fiscal year +/- 1 month",
                               "BUDAT", value=head.get("BUDAT")))
        # DQ-015 no posting date in the future
        if posting_date > today:
            out.append(Finding("DQ-015", "ERR-MAP-020", "BLOCK", "posting date is in the future", "BUDAT",
                               value=head.get("BUDAT")))
        # DQ-024 posting period matches the posting date month (special periods 13-16 are skipped)
        if 1 <= period <= 12:
            fiscal_period = fiscal_period_to_calendar(fiscal_year, period)
            period_month = (fiscal_period.calendarYear, fiscal_period.calendarMonth)
            if period_month != (posting_date.year, posting_date.month):
                out.append(Finding("DQ-024", "ERR-MAP-012", "BLOCK",
                                   "POPER does not match posting date month",
                                   "POPER", value=f"{period} vs {posting_date.isoformat()}"))

    # DQ-016 document date at most 30 days after the posting date
    if posting_date and document_date and document_date > posting_date + timedelta(days=30):
        out.append(Finding("DQ-016", "ERR-MAP-020", "BLOCK",
                           "document date more than 30 days after posting date",
                           "BLDAT", value=head.get("BLDAT")))
    return out


def _check_balance(lines: list[dict]) -> list[Finding]:
    """DQ-022: the document balances to zero in local (HSL) and group (KSL) currency."""
    out: list[Finding] = []
    for field_name in ("HSL", "KSL"):
        amounts = [_to_decimal(line.get(field_name)) for line in lines]
        # Lines with a missing amount are already blocked by DQ-003
        if all(amount is not None for amount in amounts) and sum(amounts) != 0:
            total = sum(amounts)
            out.append(Finding("DQ-022", "ERR-MAP-010", "BLOCK",
                               f"document not balanced: sum {field_name} = {total}",
                               field_name, value=str(total)))
    return out


def _check_gst(head: dict, lines: list[dict]) -> list[Finding]:
    """DQ-025: the GST components on the header are consistent with each other.
    DQ-026: they add up to the amounts on the tax lines."""
    out: list[Finding] = []
    components = {name: _to_decimal(head.get(f"ZZ_{name.upper()}_HSL") or "0") or Decimal(0)
                  for name in _GST_COMPONENTS}
    cgst, sgst, igst, utgst = components["cgst"], components["sgst"], components["igst"], components["utgst"]
    # IGST (inter-state) excludes CGST/SGST/UTGST; SGST and UTGST exclude each other; CGST = SGST + UTGST
    has_negative = any(amount < 0 for amount in components.values())
    igst_with_local_tax = igst > 0 and cgst + sgst + utgst > 0
    sgst_with_utgst = sgst > 0 and utgst > 0
    cgst_mismatch = abs(cgst - (sgst + utgst)) > Decimal("0.01")
    if has_negative or igst_with_local_tax or sgst_with_utgst or cgst_mismatch:
        out.append(Finding("DQ-025", "ERR-MAP-015", "BLOCK", "inconsistent GST components",
                           value=", ".join(f"{name}={amount}" for name, amount in components.items())))

    tax_amounts = (abs(_to_decimal(line.get("HSL")) or 0) for line in lines if line.get("KTOSL") in GST_KTOSL)
    tax_line_total = sum(tax_amounts, Decimal(0))
    component_total = sum(components.values())
    if tax_line_total != component_total:
        out.append(Finding("DQ-026", "ERR-MAP-015", "BLOCK", "GST components do not tie to tax lines",
                           value=f"components {component_total} vs tax lines {tax_line_total}"))
    return out


def check_document(lines: list[dict], today: date) -> list[Finding]:
    """Run all GL rules on one document and return the findings in a fixed order.

    `today` is the calendar date in IST (used by DQ-015). The header fields are read from the first
    line, because SAP repeats the document header (BKPF) on every line.
    """
    if not lines:
        return [Finding("DQ-001", "ERR-MAP-001", "BLOCK", "document has no lines")]
    head = lines[0]

    # DQ-021 is checked first: without a tenant for the company code nothing else matters
    if head.get("RBUKRS") not in COMPANY_CODES:
        return [Finding("DQ-021", "ERR-MAP-008", "DLQ", "company code has no FinSight tenant mapping",
                        "RBUKRS", value=head.get("RBUKRS"))]

    out: list[Finding] = []
    for line in lines:
        out += _check_line(line)
    out += _check_header(head, today)
    out += _check_balance(lines)
    out += _check_gst(head, lines)
    return out


def route(findings: list[Finding]) -> str:
    """Decide where the document goes: "LOAD", "BEQ" (business exception queue) or "DLQ"."""
    actions = {finding.action for finding in findings}
    if "DLQ" in actions:
        return "DLQ"
    if "BLOCK" in actions:
        return "BEQ"
    return "LOAD"
