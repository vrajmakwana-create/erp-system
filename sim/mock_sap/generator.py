"""Generates realistic Universal Journal documents (ACDOCA + BKPF + BSET-derived GST fields) in the
SRC-001 CDS field format: YYYYMMDD dates, zero-padded numbers, signed HSL (debit +, credit -).

Every clean document balances (sum HSL = 0). `bad_kind` injects one known defect per document so the
data-quality rules of D5 can be tested. Pure functions: the FastAPI app adds numbers and storage.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_EVEN, Decimal

from sim.common.guardrails import IST
from sim.common.reference_data import COMPANY_CODES

D = Decimal
CENT = D("0.01")

# Defects and the D5 rule that must catch each one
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
_USD_RATE = D("83.25")


def fiscal_for(d: date) -> tuple[int, int]:
    """Fiscal year variant V3: GJAHR and posting period (1 = April ... 12 = March)."""
    return (d.year, d.month - 3) if d.month >= 4 else (d.year - 1, d.month + 9)


def sap_date(d: date) -> str:
    return d.strftime("%Y%m%d")


def amt(x: Decimal) -> str:
    return f"{x.quantize(CENT, rounding=ROUND_HALF_EVEN):.2f}"


def _r2(x: Decimal) -> Decimal:
    return x.quantize(CENT, rounding=ROUND_HALF_EVEN)


@dataclass
class DocHeader:
    bukrs: str
    gjahr: int
    belnr: int
    blart: str
    budat: str
    bldat: str
    poper: int
    tcode: str
    usnam: str
    xblnr: str
    werks: str
    currency: str = "INR"  # transaction currency


def today_ist(now: datetime | None = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(IST).date()


def plan_dates(rng: random.Random, today: date, kind: str, special: bool) -> tuple[date, date, int, int]:
    """Return (posting date, document date, GJAHR, POPER)."""
    if special:
        gjahr, _ = fiscal_for(today)
        if date(gjahr + 1, 3, 31) > today:
            gjahr -= 1
        budat = date(gjahr + 1, 3, 31)
        return budat, budat, gjahr, rng.randint(13, 16)
    budat = today - timedelta(days=rng.randint(0, 3))
    if kind == "future_date":
        budat = today + timedelta(days=10)
    bldat = budat - timedelta(days=rng.randint(0, 5))
    gjahr, poper = fiscal_for(budat)
    return budat, bldat, gjahr, poper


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
    gst = {"cgst": D(0), "sgst": D(0), "igst": D(0), "utgst": D(0), "cess": D(0)}
    ts = timestamp or datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    cc_info = COMPANY_CODES[header.bukrs]

    def add(racct: str, drcrk: str, amount: Decimal, **kw) -> dict:
        n = len(lines) + 1
        signed = amount if drcrk == "S" else -amount
        if header.currency == "INR":
            wsl = signed
        else:
            wsl = _r2(signed / _USD_RATE)
        line = {
            "RCLNT": "100", "RLDNR": "0L", "RBUKRS": header.bukrs, "GJAHR": f"{header.gjahr:04d}",
            "BELNR": f"{header.belnr:010d}", "DOCLN": f"{n:06d}", "BUZEI": f"{n:03d}",
            "BLART": header.blart, "BUDAT": header.budat, "BLDAT": header.bldat,
            "POPER": f"{header.poper:03d}", "MONAT": f"{min(header.poper, 12):02d}",
            "RACCT": racct.zfill(10), "DRCRK": drcrk, "KOART": kw.get("koart", "S"),
            "HSL": amt(signed), "RHCUR": "INR", "WSL": amt(wsl), "RWCUR": header.currency,
            "KSL": amt(signed), "RKCUR": "INR",
            "KOSTL": kw.get("kostl", "").zfill(10) if kw.get("kostl") else "",
            "PRCTR": kw.get("prctr", "").zfill(10) if kw.get("prctr") else "",
            "SEGMENT": "MFG_AUTO", "KOKRS": "MCCA", "WERKS": header.werks, "BUPLA": cc_info["bupla"],
            "LIFNR": kw.get("lifnr", ""), "KUNNR": kw.get("kunnr", ""),
            "MWSKZ": kw.get("mwskz", ""), "KTOSL": kw.get("ktosl", ""),
            "SGTXT": kw.get("sgtxt", ""), "XBLNR": header.xblnr, "USNAM": header.usnam,
            "TCODE": header.tcode, "STBLG": "", "STJAH": "", "XREVERSING": "", "XREVERSED": "",
            "XNEGP": "", "RASSC": "", "TIMESTAMP": ts,
            "ODQ_CHANGEMODE": "C", "ODQ_ENTITYCNTR": 1,
        }
        lines.append(line)
        return line

    base = _r2(D(rng.randint(5_000_00, 5_00_000_00)) / 100)
    prctr = rng.choice(_PROFIT_CENTRES)
    kostl = rng.choice(_COST_CENTRES)
    if bad_kind == "missing_cost_centre":
        kostl = ""
    elif bad_kind == "unknown_cost_centre":
        kostl = "999999"
    expense_acct = "999000" if bad_kind == "unknown_account" else rng.choice(_EXPENSE_ACCOUNTS)

    if template == "vendor_invoice":
        lifnr = f"{rng.randint(300001, 300099):010d}"
        if bad_kind == "gst_mix":
            inter_state = False  # CGST + SGST, then IGST is added on top
        if inter_state:
            gst["igst"] = _r2(base * D("0.18"))
        else:
            gst["cgst"] = gst["sgst"] = _r2(base * D("0.09"))
        if bad_kind == "gst_mix":
            gst["igst"] = _r2(base * D("0.05"))
        total = base + sum(gst.values())
        add("211000", "H", total, koart="K", lifnr=lifnr, sgtxt=f"Invoice {header.xblnr}")
        add(expense_acct, "S", base, kostl=kostl, prctr=prctr, mwskz="G2" if inter_state else "G1",
            sgtxt="Machine spares and service")
        for comp, acct, key in (("cgst", "135110", "JIC"), ("sgst", "135120", "JIS"), ("igst", "135130", "JII")):
            if gst[comp] > 0:
                add(acct, "S", gst[comp], prctr=prctr, ktosl=key, mwskz="G2" if inter_state else "G1",
                    sgtxt=f"{comp.upper()} input")
    elif template == "customer_invoice":
        kunnr = f"{rng.randint(500001, 500099):010d}"
        if inter_state:
            gst["igst"] = _r2(base * D("0.18"))
        else:
            gst["cgst"] = gst["sgst"] = _r2(base * D("0.09"))
        total = base + sum(gst.values())
        add("140000", "S", total, koart="D", kunnr=kunnr, sgtxt=f"Billing {header.xblnr}")
        add("400000", "H", base, prctr=prctr, mwskz="O2" if inter_state else "O1", sgtxt="Finished goods")
        for comp, acct, key in (("cgst", "235110", "JOC"), ("sgst", "235120", "JOS"), ("igst", "235130", "JOI")):
            if gst[comp] > 0:
                add(acct, "H", gst[comp], prctr=prctr, ktosl=key, mwskz="O2" if inter_state else "O1",
                    sgtxt=f"{comp.upper()} output")
    elif template == "vendor_payment":
        lifnr = f"{rng.randint(300001, 300099):010d}"
        add("211000", "S", base, koart="K", lifnr=lifnr, sgtxt="Payment run F110")
        add("113100", "H", base, prctr=prctr, sgtxt="HDFC outgoing")
    else:  # general_journal
        add(expense_acct, "S", base, kostl=kostl, prctr=prctr, sgtxt="Power accrual")
        add("219000", "H", base, prctr=prctr, sgtxt="Accrued expenses")

    for line in lines:
        line["ZZ_CGST_HSL"] = amt(gst["cgst"])
        line["ZZ_SGST_HSL"] = amt(gst["sgst"])
        line["ZZ_IGST_HSL"] = amt(gst["igst"])
        line["ZZ_UTGST_HSL"] = amt(gst["utgst"])
        line["ZZ_CESS_HSL"] = amt(gst["cess"])

    if bad_kind == "unbalanced":
        line = lines[1]
        for f in ("HSL", "KSL", "WSL"):
            line[f] = amt(D(line[f]) + D("1.50"))
    if bad_kind == "invalid_date":
        for line in lines:
            line["BLDAT"] = f"{header.gjahr + 1}0231"  # 31 February
    if bad_kind == "bad_currency":
        for line in lines:
            line["RWCUR"] = "XXX"
    return lines


def build_reversal(original: list[dict], new_belnr: int, today: date, timestamp: str) -> tuple[list[dict], list[dict]]:
    """FB08 reversal. Returns (reversing document lines, updated original lines)."""
    gjahr, poper = fiscal_for(today)
    rev: list[dict] = []
    upd: list[dict] = []
    for line in sorted(original, key=lambda r: r["DOCLN"]):
        r = dict(line)
        r.update({
            "GJAHR": f"{gjahr:04d}", "BELNR": f"{new_belnr:010d}", "BUDAT": sap_date(today),
            "BLDAT": sap_date(today), "POPER": f"{poper:03d}", "MONAT": f"{poper:02d}",
            "DRCRK": "H" if line["DRCRK"] == "S" else "S",
            "HSL": amt(-D(line["HSL"])), "WSL": amt(-D(line["WSL"])), "KSL": amt(-D(line["KSL"])),
            "STBLG": line["BELNR"], "STJAH": line["GJAHR"], "XREVERSING": "X", "XREVERSED": "",
            "TCODE": "FB08", "TIMESTAMP": timestamp, "ODQ_CHANGEMODE": "C", "ODQ_ENTITYCNTR": 1,
            "SGTXT": f"Reversal of {line['BELNR']}",
        })
        rev.append(r)
        u = dict(line)
        u.update({
            "STBLG": f"{new_belnr:010d}", "STJAH": f"{gjahr:04d}", "XREVERSED": "X",
            "TIMESTAMP": timestamp, "ODQ_CHANGEMODE": "U", "ODQ_ENTITYCNTR": int(line.get("ODQ_ENTITYCNTR", 1)) + 1,
        })
        upd.append(u)
    return rev, upd


def header_for(rng: random.Random, bukrs: str, gjahr: int, belnr: int, template: str,
               budat: date, bldat_value: date, poper: int, fx: bool) -> DocHeader:
    blart, tcode, user = {
        "vendor_invoice": ("KR", "FB60", "AP_CLERK03"),
        "customer_invoice": ("DR", "FB70", "AR_CLERK01"),
        "vendor_payment": ("KZ", "F110", "TREASURY02"),
        "general_journal": ("SA", "FB50", "GL_ACCT01"),
    }[template]
    werks = rng.choice(COMPANY_CODES[bukrs]["plants"])
    return DocHeader(
        bukrs=bukrs, gjahr=gjahr, belnr=belnr, blart=blart, budat=sap_date(budat),
        bldat=sap_date(bldat_value), poper=poper, tcode=tcode, usnam=user,
        xblnr=f"{werks}/{gjahr % 100:02d}-{(gjahr + 1) % 100:02d}/{belnr % 10000:04d}",
        werks=werks, currency="USD" if fx and template == "vendor_invoice" else "INR",
    )
