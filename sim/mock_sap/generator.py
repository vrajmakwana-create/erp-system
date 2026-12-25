"""Generates realistic SAP journal entry documents for the mock SAP app.

Lines use the SAP source format: YYYYMMDD dates, zero-padded numbers and a signed HSL amount
(debit positive, credit negative), plus the GST amounts per document. Every clean document balances
(sum of HSL = 0). `bad_kind` injects one known defect per document so the data-quality rules can be
tested. These are pure functions: the mock SAP app assigns document numbers and stores the lines.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal

from sim.common.reference_data import COMPANY_CODES

CENT = Decimal("0.01")

# Defects that can be injected, and the data-quality rule that must catch each one
BAD_KINDS: dict[str, str] = {
    "future_date": "DQ-015",
    "invalid_date": "DQ-005",
    "missing_cost_centre": "DQ-018",
    "unknown_cost_centre": "DQ-018",
    "unbalanced": "DQ-022",
    "bad_currency": "DQ-006",
    "gst_mix": "DQ-025",
    "unknown_account": "DQ-017",
}
TEMPLATES = ("vendor_invoice", "customer_invoice", "vendor_payment", "general_journal")
_EXPENSE_ACCOUNTS = ("610200", "500000", "620000")
_COST_CENTRES = ("110100", "110200", "120100", "130100", "210100", "310100")
_PROFIT_CENTRES = ("101000", "102000", "201000", "301000")
_USD_RATE = Decimal("83.25")  # INR per USD for foreign currency invoices

# GST component -> (GL account, SAP tax key KTOSL) for input tax (purchases) and output tax (sales)
_INPUT_GST_ACCOUNTS = (("cgst", "135110", "JIC"), ("sgst", "135120", "JIS"), ("igst", "135130", "JII"))
_OUTPUT_GST_ACCOUNTS = (("cgst", "235110", "JOC"), ("sgst", "235120", "JOS"), ("igst", "235130", "JOI"))


def fiscal_year_and_period(day: date) -> tuple[int, int]:
    """Fiscal year (GJAHR) and posting period for a date; the year runs April (1) to March (12)."""
    if day.month >= 4:
        return day.year, day.month - 3
    return day.year - 1, day.month + 9


def sap_date(day: date) -> str:
    """Format a date the SAP way: YYYYMMDD."""
    return day.strftime("%Y%m%d")


def _round_to_cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_EVEN)


def _format_amount(value: Decimal) -> str:
    """Amount as a string with exactly two decimals, for example "1500.00"."""
    return f"{_round_to_cents(value):.2f}"


@dataclass
class DocHeader:
    """Document header fields (SAP names) shared by every line of one document."""

    bukrs: str      # company code
    gjahr: int      # fiscal year
    belnr: int      # document number
    blart: str      # document type
    budat: str      # posting date, YYYYMMDD
    bldat: str      # document date, YYYYMMDD
    poper: int      # posting period, 13-16 are year-end special periods
    tcode: str      # SAP transaction that posted it
    usnam: str      # user name
    xblnr: str      # external reference (invoice number)
    werks: str      # plant
    currency: str = "INR"  # transaction currency


def plan_dates(rng: random.Random, today: date, kind: str, special: bool) -> tuple[date, date, int, int]:
    """Return (posting date, document date, fiscal year, posting period) for a new document.

    Special-period documents are posted on 31 March of the last closed fiscal year.
    """
    if special:
        fiscal_year, _ = fiscal_year_and_period(today)
        if date(fiscal_year + 1, 3, 31) > today:
            fiscal_year -= 1
        posting_date = date(fiscal_year + 1, 3, 31)
        return posting_date, posting_date, fiscal_year, rng.randint(13, 16)
    posting_date = today - timedelta(days=rng.randint(0, 3))
    if kind == "future_date":
        posting_date = today + timedelta(days=10)
    document_date = posting_date - timedelta(days=rng.randint(0, 5))
    fiscal_year, period = fiscal_year_and_period(posting_date)
    return posting_date, document_date, fiscal_year, period


def _new_line(
    header: DocHeader,
    line_number: int,
    account: str,
    debit_credit: str,
    amount: Decimal,
    timestamp: str,
    *,
    account_type: str = "S",
    cost_centre: str = "",
    profit_centre: str = "",
    vendor: str = "",
    customer: str = "",
    tax_code: str = "",
    tax_key: str = "",
    text: str = "",
) -> dict:
    """One line in SAP format. `debit_credit` is "S" (debit) or "H" (credit); `amount` is positive."""
    signed = amount if debit_credit == "S" else -amount
    if header.currency == "INR":
        transaction_amount = signed
    else:
        transaction_amount = _round_to_cents(signed / _USD_RATE)
    company = COMPANY_CODES[header.bukrs]
    return {
        "RCLNT": "100", "RLDNR": "0L", "RBUKRS": header.bukrs, "GJAHR": f"{header.gjahr:04d}",
        "BELNR": f"{header.belnr:010d}", "DOCLN": f"{line_number:06d}", "BUZEI": f"{line_number:03d}",
        "BLART": header.blart, "BUDAT": header.budat, "BLDAT": header.bldat,
        "POPER": f"{header.poper:03d}", "MONAT": f"{min(header.poper, 12):02d}",
        "RACCT": account.zfill(10), "DRCRK": debit_credit, "KOART": account_type,
        "HSL": _format_amount(signed), "RHCUR": "INR",
        "WSL": _format_amount(transaction_amount), "RWCUR": header.currency,
        "KSL": _format_amount(signed), "RKCUR": "INR",
        "KOSTL": cost_centre.zfill(10) if cost_centre else "",
        "PRCTR": profit_centre.zfill(10) if profit_centre else "",
        "SEGMENT": "MFG_AUTO", "KOKRS": "MCCA", "WERKS": header.werks, "BUPLA": company["bupla"],
        "LIFNR": vendor, "KUNNR": customer,
        "MWSKZ": tax_code, "KTOSL": tax_key,
        "SGTXT": text, "XBLNR": header.xblnr, "USNAM": header.usnam,
        "TCODE": header.tcode, "STBLG": "", "STJAH": "", "XREVERSING": "", "XREVERSED": "",
        "XNEGP": "", "RASSC": "", "TIMESTAMP": timestamp,
        "ODQ_CHANGEMODE": "C", "ODQ_ENTITYCNTR": 1,
    }


def _split_gst(gst: dict[str, Decimal], net_amount: Decimal, inter_state: bool) -> None:
    """Fill in 18% GST: IGST when the trade is between two states, otherwise 9% CGST + 9% SGST."""
    if inter_state:
        gst["igst"] = _round_to_cents(net_amount * Decimal("0.18"))
    else:
        gst["cgst"] = gst["sgst"] = _round_to_cents(net_amount * Decimal("0.09"))


def _inject_defect(lines: list[dict], header: DocHeader, bad_kind: str | None) -> None:
    """Apply the defects that are easiest to add after the lines are built."""
    if bad_kind == "unbalanced":
        line = lines[1]
        for field in ("HSL", "KSL", "WSL"):
            line[field] = _format_amount(Decimal(line[field]) + Decimal("1.50"))
    if bad_kind == "invalid_date":
        for line in lines:
            line["BLDAT"] = f"{header.gjahr + 1}0231"  # 31 February
    if bad_kind == "bad_currency":
        for line in lines:
            line["RWCUR"] = "XXX"


def build_document(
    rng: random.Random,
    header: DocHeader,
    template: str,
    *,
    bad_kind: str | None = None,
    inter_state: bool = False,
    timestamp: str | None = None,
) -> list[dict]:
    """Build all lines of one document. ZZ_CHANGE_SEQ is filled by the caller."""
    lines: list[dict] = []
    gst = {component: Decimal(0) for component in ("cgst", "sgst", "igst", "utgst", "cess")}
    change_timestamp = timestamp or datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")

    def add_line(account: str, debit_credit: str, amount: Decimal, **fields) -> None:
        line_number = len(lines) + 1
        line = _new_line(header, line_number, account, debit_credit, amount, change_timestamp, **fields)
        lines.append(line)

    # The random calls below must stay in this order so a seed always produces the same document.
    net_amount = _round_to_cents(Decimal(rng.randint(5_000_00, 5_00_000_00)) / 100)
    profit_centre = rng.choice(_PROFIT_CENTRES)
    cost_centre = rng.choice(_COST_CENTRES)
    if bad_kind == "missing_cost_centre":
        cost_centre = ""
    elif bad_kind == "unknown_cost_centre":
        cost_centre = "999999"
    expense_account = "999000" if bad_kind == "unknown_account" else rng.choice(_EXPENSE_ACCOUNTS)

    if template == "vendor_invoice":
        vendor = f"{rng.randint(300001, 300099):010d}"
        if bad_kind == "gst_mix":
            inter_state = False  # CGST + SGST, then IGST is added on top
        _split_gst(gst, net_amount, inter_state)
        if bad_kind == "gst_mix":
            gst["igst"] = _round_to_cents(net_amount * Decimal("0.05"))
        tax_code = "G2" if inter_state else "G1"
        total = net_amount + sum(gst.values())
        add_line("211000", "H", total, account_type="K", vendor=vendor, text=f"Invoice {header.xblnr}")
        add_line(expense_account, "S", net_amount, cost_centre=cost_centre, profit_centre=profit_centre,
                 tax_code=tax_code, text="Machine spares and service")
        for component, account, tax_key in _INPUT_GST_ACCOUNTS:
            if gst[component] > 0:
                add_line(account, "S", gst[component], profit_centre=profit_centre, tax_key=tax_key,
                         tax_code=tax_code, text=f"{component.upper()} input")
    elif template == "customer_invoice":
        customer = f"{rng.randint(500001, 500099):010d}"
        _split_gst(gst, net_amount, inter_state)
        tax_code = "O2" if inter_state else "O1"
        total = net_amount + sum(gst.values())
        add_line("140000", "S", total, account_type="D", customer=customer, text=f"Billing {header.xblnr}")
        add_line("400000", "H", net_amount, profit_centre=profit_centre, tax_code=tax_code,
                 text="Finished goods")
        for component, account, tax_key in _OUTPUT_GST_ACCOUNTS:
            if gst[component] > 0:
                add_line(account, "H", gst[component], profit_centre=profit_centre, tax_key=tax_key,
                         tax_code=tax_code, text=f"{component.upper()} output")
    elif template == "vendor_payment":
        vendor = f"{rng.randint(300001, 300099):010d}"
        add_line("211000", "S", net_amount, account_type="K", vendor=vendor, text="Payment run F110")
        add_line("113100", "H", net_amount, profit_centre=profit_centre, text="HDFC outgoing")
    else:  # general_journal
        add_line(expense_account, "S", net_amount, cost_centre=cost_centre, profit_centre=profit_centre,
                 text="Power accrual")
        add_line("219000", "H", net_amount, profit_centre=profit_centre, text="Accrued expenses")

    # Every line carries the GST totals of the whole document
    for line in lines:
        line["ZZ_CGST_HSL"] = _format_amount(gst["cgst"])
        line["ZZ_SGST_HSL"] = _format_amount(gst["sgst"])
        line["ZZ_IGST_HSL"] = _format_amount(gst["igst"])
        line["ZZ_UTGST_HSL"] = _format_amount(gst["utgst"])
        line["ZZ_CESS_HSL"] = _format_amount(gst["cess"])

    _inject_defect(lines, header, bad_kind)
    return lines


def build_reversal(
    original: list[dict], new_belnr: int, today: date, timestamp: str
) -> tuple[list[dict], list[dict]]:
    """Reverse a document today (SAP transaction FB08).

    Returns (lines of the new reversing document, new versions of the original lines marked as reversed).
    """
    fiscal_year, period = fiscal_year_and_period(today)
    reversing_lines: list[dict] = []
    updated_originals: list[dict] = []
    for line in sorted(original, key=lambda item: item["DOCLN"]):
        reversing = dict(line)
        reversing.update({
            "GJAHR": f"{fiscal_year:04d}", "BELNR": f"{new_belnr:010d}", "BUDAT": sap_date(today),
            "BLDAT": sap_date(today), "POPER": f"{period:03d}", "MONAT": f"{period:02d}",
            "DRCRK": "H" if line["DRCRK"] == "S" else "S",
            "HSL": _format_amount(-Decimal(line["HSL"])),
            "WSL": _format_amount(-Decimal(line["WSL"])),
            "KSL": _format_amount(-Decimal(line["KSL"])),
            "STBLG": line["BELNR"], "STJAH": line["GJAHR"], "XREVERSING": "X", "XREVERSED": "",
            "TCODE": "FB08", "TIMESTAMP": timestamp, "ODQ_CHANGEMODE": "C", "ODQ_ENTITYCNTR": 1,
            "SGTXT": f"Reversal of {line['BELNR']}",
        })
        reversing_lines.append(reversing)
        updated = dict(line)
        updated.update({
            "STBLG": f"{new_belnr:010d}", "STJAH": f"{fiscal_year:04d}", "XREVERSED": "X",
            "TIMESTAMP": timestamp, "ODQ_CHANGEMODE": "U",
            "ODQ_ENTITYCNTR": int(line.get("ODQ_ENTITYCNTR", 1)) + 1,
        })
        updated_originals.append(updated)
    return reversing_lines, updated_originals


def header_for(rng: random.Random, bukrs: str, gjahr: int, belnr: int, template: str,
               budat: date, bldat_value: date, poper: int, fx: bool) -> DocHeader:
    """Build the header for a new document of the given template. `fx` makes vendor invoices USD."""
    document_type, transaction, user = {
        "vendor_invoice": ("KR", "FB60", "AP_CLERK03"),
        "customer_invoice": ("DR", "FB70", "AR_CLERK01"),
        "vendor_payment": ("KZ", "F110", "TREASURY02"),
        "general_journal": ("SA", "FB50", "GL_ACCT01"),
    }[template]
    plant = rng.choice(COMPANY_CODES[bukrs]["plants"])
    return DocHeader(
        bukrs=bukrs, gjahr=gjahr, belnr=belnr, blart=document_type, budat=sap_date(budat),
        bldat=sap_date(bldat_value), poper=poper, tcode=transaction, usnam=user,
        xblnr=f"{plant}/{gjahr % 100:02d}-{(gjahr + 1) % 100:02d}/{belnr % 10000:04d}",
        werks=plant, currency="USD" if fx and template == "vendor_invoice" else "INR",
    )
