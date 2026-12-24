"""Reference implementation of pure transformation functions used by the
Transformation Engine (D1 component 6). These functions are the executable
oracle for the functional tests in D7 (docs/D7_Integration_Testing_Plan_v1.md).

Mapping references (D3, mappings/):
  - fiscal_period_to_calendar  -> MAP-GL-011 / MAP-GL-016 fiscal period mapping V3, TST-FUN-005
  - document_key / line_key    -> MAP-GL-001 CONCAT(BUKRS,'-',GJAHR,'-',LTRIM(BELNR,'0')), MAP-GL-013
  - sap_date_to_iso            -> SAP DATS (YYYYMMDD) -> ISO 8601, ERR-MAP-002
  - validate_gstin             -> GSTIN format + check digit, Case Study 3 / TST-FUN-011
  - check_debit_credit_balance -> recon checksum (D5), TST-REC-001
  - backoff_wait               -> D4 retry policy min(cap, random(base, base*2^attempt))
  - idempotency_key            -> D2 Idempotency-Key header
  - invert_gdatu               -> TCURR GDATU inverted date handling
  - round_amount               -> half-even rounding by ISO 4217 minor units
  - implied_exchange_rate      -> HSL/WSL check (TST-FUN-002), ERR-MAP-006 on division by zero
  - check_amount_precision     -> DECIMAL(23,2) guard, ERR-MAP-011

Standard library only (Python 3.12).
"""
from __future__ import annotations

import hashlib
import random
import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Callable, Iterable, Mapping, Optional


class TransformationError(ValueError):
    """Raised with a D4 error code so the caller can route the record (DLQ / BEQ)."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(f"{error_code}: {message}")
        self.error_code = error_code


# ---------------------------------------------------------------------------
# Fiscal period mapping, fiscal year variant V3 (April - March)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FiscalPeriod:
    fiscalYear: str          # e.g. "FY2025-26"
    fiscalPeriod: int        # 1..12 (special periods 13-16 report as 12, MAP-GL-011)
    calendarYear: int
    calendarMonth: int       # 1..12
    isSpecialPeriod: bool
    adjustmentPeriod: Optional[int]  # 13..16 for special periods, else None


def fiscal_period_to_calendar(gjahr: int, period: int) -> FiscalPeriod:
    """Map SAP GJAHR + posting period (001-016) to calendar month for variant V3.

    Period 001 = April of GJAHR ... 009 = December of GJAHR,
    010 = January ... 012 = March of GJAHR+1.
    Special periods 013-016 -> fiscalPeriod 12 (March of GJAHR+1) with
    isSpecialPeriod=True and adjustmentPeriod=13..16 (MAP-GL-011, MAP-GL-016).
    """
    if not isinstance(gjahr, int) or not 1900 <= gjahr <= 9998:
        raise TransformationError("ERR-MAP-012", f"invalid fiscal year {gjahr!r}")
    if not isinstance(period, int) or not 1 <= period <= 16:
        raise TransformationError("ERR-MAP-012", f"invalid fiscal period {period!r}")

    fy_label = f"FY{gjahr}-{(gjahr + 1) % 100:02d}"
    if period <= 9:
        return FiscalPeriod(fy_label, period, gjahr, period + 3, False, None)
    if period <= 12:
        return FiscalPeriod(fy_label, period, gjahr + 1, period - 9, False, None)
    return FiscalPeriod(fy_label, 12, gjahr + 1, 3, True, period)


# ---------------------------------------------------------------------------
# Business keys (MAP-GL-001)
# ---------------------------------------------------------------------------
def document_key(bukrs: str, gjahr: str | int, belnr: str) -> str:
    """CONCAT(BUKRS,'-',GJAHR,'-',LTRIM(BELNR,'0')) e.g. MC01-2025-100000123."""
    bukrs = (bukrs or "").strip()
    gjahr_s = str(gjahr).strip()
    belnr_s = (belnr or "").strip()
    if not bukrs or not gjahr_s or not belnr_s:
        raise TransformationError("ERR-MAP-001", "BUKRS, GJAHR and BELNR are mandatory")
    if not re.fullmatch(r"\d{4}", gjahr_s):
        raise TransformationError("ERR-MAP-012", f"GJAHR must be 4 digits, got {gjahr_s!r}")
    stripped = belnr_s.lstrip("0") or "0"   # all-zero BELNR keeps a single '0'
    return f"{bukrs}-{gjahr_s}-{stripped}"


def line_key(bukrs: str, gjahr: str | int, belnr: str, buzei: str | int) -> str:
    """MAP-GL-013: document key + '-' + BUZEI as NUMC3 (e.g. MC01-2025-100000123-001)."""
    item = str(buzei).strip()
    if not re.fullmatch(r"\d{1,3}", item):
        raise TransformationError("ERR-MAP-001", f"BUZEI must be NUMC3, got {buzei!r}")
    return f"{document_key(bukrs, gjahr, belnr)}-{int(item):03d}"


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------
def sap_date_to_iso(value: Optional[str]) -> Optional[str]:
    """SAP DATS 'YYYYMMDD' -> 'YYYY-MM-DD'.

    '00000000', '' and None mean "no date" in SAP and return None.
    Anything else that is not a valid calendar date raises ERR-MAP-002.
    """
    if value is None:
        return None
    v = str(value).strip()
    if v in ("", "00000000"):
        return None
    if not re.fullmatch(r"\d{8}", v):
        raise TransformationError("ERR-MAP-002", f"not YYYYMMDD: {value!r}")
    try:
        return date(int(v[0:4]), int(v[4:6]), int(v[6:8])).isoformat()
    except ValueError as exc:
        raise TransformationError("ERR-MAP-002", f"invalid calendar date {value!r}") from exc


def invert_gdatu(yyyymmdd: str) -> str:
    """TCURR stores GDATU as 99999999 - YYYYMMDD. The function is its own inverse."""
    if not re.fullmatch(r"\d{8}", yyyymmdd):
        raise TransformationError("ERR-MAP-002", f"not an 8 digit date: {yyyymmdd!r}")
    return f"{99999999 - int(yyyymmdd):08d}"


# ---------------------------------------------------------------------------
# GSTIN validation (format + check digit)
# ---------------------------------------------------------------------------
GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_GSTIN_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_check_digit(first14: str) -> str:
    """Compute the 15th (check) character of a GSTIN (base-36, alternating 1/2 weights)."""
    total = 0
    for i, ch in enumerate(first14):
        product = _GSTIN_CHARSET.index(ch) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return _GSTIN_CHARSET[(36 - total % 36) % 36]


def validate_gstin(gstin: Optional[str], verify_checksum: bool = True) -> bool:
    """True if GSTIN matches the format, a valid state code (01-38, 97, 99) and check digit."""
    if not gstin:
        return False
    g = gstin.strip().upper()
    if not GSTIN_REGEX.fullmatch(g):
        return False
    state = int(g[:2])
    if not (1 <= state <= 38 or state in (97, 99)):
        return False
    return gstin_check_digit(g[:14]) == g[14] if verify_checksum else True


def gst_supply_type(supplier_gstin: str, recipient_gstin: str) -> str:
    """INTRA_STATE (CGST+SGST) when state codes match, else INTER_STATE (IGST)."""
    return "INTRA_STATE" if supplier_gstin[:2] == recipient_gstin[:2] else "INTER_STATE"


# ---------------------------------------------------------------------------
# Debit / credit balance (ACDOCA DRCRK S = debit, H = credit)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class BalanceResult:
    debit: Decimal
    credit: Decimal
    variance: Decimal
    balanced: bool


def check_debit_credit_balance(
    lines: Iterable[Mapping[str, object]], tolerance: Decimal = Decimal("0.00")
) -> BalanceResult:
    """Sum HSL by DRCRK. SAP stores credits as negative HSL; we compare absolute sums.

    Each line: {'DRCRK': 'S'|'H', 'HSL': '1234.50'}.
    """
    debit = Decimal("0")
    credit = Decimal("0")
    for line in lines:
        indicator = line.get("DRCRK")
        amount = abs(Decimal(str(line.get("HSL"))))
        if indicator == "S":
            debit += amount
        elif indicator == "H":
            credit += amount
        else:
            raise TransformationError("ERR-MAP-001", f"DRCRK must be S or H, got {indicator!r}")
    variance = (debit - credit).copy_abs()
    return BalanceResult(debit, credit, variance, variance <= tolerance)


# ---------------------------------------------------------------------------
# Currency rounding (half-even, ISO 4217 minor units)
# ---------------------------------------------------------------------------
_MINOR_UNITS = {"INR": 2, "USD": 2, "EUR": 2, "GBP": 2, "JPY": 0, "KWD": 3, "BHD": 3}


def round_amount(amount: Decimal | str, currency: str) -> Decimal:
    if currency not in _MINOR_UNITS:
        raise TransformationError("ERR-MAP-004", f"unknown ISO 4217 code {currency!r}")
    exp = Decimal(1).scaleb(-_MINOR_UNITS[currency])
    return Decimal(str(amount)).quantize(exp, rounding=ROUND_HALF_EVEN)


def implied_exchange_rate(amount_lc: Decimal | str, amount_tc: Decimal | str) -> Decimal:
    """HSL / WSL to 5 decimals (DEC 9,5 as KURSF). Division by zero -> ERR-MAP-006."""
    lc, tc = Decimal(str(amount_lc)), Decimal(str(amount_tc))
    if tc == 0:
        raise TransformationError("ERR-MAP-006", "division by zero: transaction amount is 0")
    return (lc / tc).copy_abs().quantize(Decimal("0.00001"), rounding=ROUND_HALF_EVEN)


def check_amount_precision(amount: Decimal | str, integer_digits: int = 21) -> Decimal:
    """Target DECIMAL(23,2): at most 21 integer digits, else ERR-MAP-011 (numeric overflow)."""
    value = Decimal(str(amount))
    if value.copy_abs() >= Decimal(10) ** integer_digits:
        raise TransformationError("ERR-MAP-011", f"amount {amount} exceeds DECIMAL(23,2)")
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)


# ---------------------------------------------------------------------------
# Retry backoff (D4): wait = min(cap, random(base, base * 2^attempt))
# ---------------------------------------------------------------------------
def backoff_wait(
    attempt: int,
    base: float = 2.0,
    cap: float = 300.0,
    rng: Callable[[float, float], float] = random.uniform,
) -> float:
    """Decorrelated-style jittered exponential backoff. attempt starts at 1."""
    if attempt < 1:
        raise ValueError("attempt starts at 1")
    upper = base * (2 ** attempt)
    return min(cap, rng(base, upper))


# ---------------------------------------------------------------------------
# Idempotency key (D2): SHA-256 of S4H|{domain}|{businessKey}|{changeSeq}
# ---------------------------------------------------------------------------
def idempotency_key(domain: str, business_key: str, change_seq: str | int) -> str:
    raw = f"S4H|{domain}|{business_key}|{change_seq}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
