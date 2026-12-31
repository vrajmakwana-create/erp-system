"""Small, pure conversion functions used by the transformer (SAP format -> FinSight format).

Each function raises TransformationError with an error code when the input cannot be converted,
so the caller can decide where the record goes (dead letter queue or business exception queue).
"""
from __future__ import annotations

import hashlib
import random
import re
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Callable, Optional


class TransformationError(ValueError):
    """A value could not be converted. `error_code` is one of the ERR-MAP-* codes."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(f"{error_code}: {message}")
        self.error_code = error_code


# Fiscal periods (fiscal year variant V3: April to March)

@dataclass(frozen=True)
class FiscalPeriod:
    fiscalYear: str          # for example "FY2025-26"
    fiscalPeriod: int        # 1..12; special periods 13-16 are reported as 12
    calendarYear: int
    calendarMonth: int       # 1..12
    isSpecialPeriod: bool
    adjustmentPeriod: Optional[int]  # 13..16 for special periods, otherwise None


def fiscal_period_to_calendar(fiscal_year: int, period: int) -> FiscalPeriod:
    """Convert SAP fiscal year + posting period (1-16) to a calendar month.

    Period 1 is April of the fiscal year, period 9 is December, period 10 is January of the
    next year and period 12 is March. Special periods 13-16 are year-end adjustments and are
    reported as period 12 (March) with isSpecialPeriod=True.
    """
    if not isinstance(fiscal_year, int) or not 1900 <= fiscal_year <= 9998:
        raise TransformationError("ERR-MAP-012", f"invalid fiscal year {fiscal_year!r}")
    if not isinstance(period, int) or not 1 <= period <= 16:
        raise TransformationError("ERR-MAP-012", f"invalid fiscal period {period!r}")

    label = f"FY{fiscal_year}-{(fiscal_year + 1) % 100:02d}"
    if period <= 9:
        return FiscalPeriod(label, period, fiscal_year, period + 3, False, None)
    if period <= 12:
        return FiscalPeriod(label, period, fiscal_year + 1, period - 9, False, None)
    return FiscalPeriod(label, 12, fiscal_year + 1, 3, True, period)


# Business keys

def alpha_out(value: Optional[str]) -> str:
    """Remove SAP's leading zeros ("0000610200" -> "610200"). Empty input gives ""."""
    value = (value or "").strip()
    if not value:
        return ""
    return value.lstrip("0") or "0"


def document_key(company_code: str, fiscal_year: str | int, document_number: str) -> str:
    """Document ID used in FinSight, for example "MC01-2025-100000123"."""
    company_code = (company_code or "").strip()
    year = str(fiscal_year).strip()
    number = (document_number or "").strip()
    if not company_code or not year or not number:
        raise TransformationError("ERR-MAP-001", "company code, fiscal year and document number are required")
    if not re.fullmatch(r"\d{4}", year):
        raise TransformationError("ERR-MAP-012", f"fiscal year must be 4 digits, got {year!r}")
    return f"{company_code}-{year}-{alpha_out(number)}"


def line_key(company_code: str, fiscal_year: str | int, document_number: str, line_item: str | int) -> str:
    """Line item ID: document ID plus a 3-digit line number, for example "MC01-2025-100000123-001"."""
    item = str(line_item).strip()
    if not re.fullmatch(r"\d{1,3}", item):
        raise TransformationError("ERR-MAP-001", f"line item must be 1-3 digits, got {line_item!r}")
    return f"{document_key(company_code, fiscal_year, document_number)}-{int(item):03d}"


# Dates

def sap_date_to_iso(value: Optional[str]) -> Optional[str]:
    """Convert an SAP date "YYYYMMDD" to "YYYY-MM-DD".

    SAP uses "00000000" or "" for "no date"; those return None.
    """
    if value is None:
        return None
    text = str(value).strip()
    if text in ("", "00000000"):
        return None
    if not re.fullmatch(r"\d{8}", text):
        raise TransformationError("ERR-MAP-002", f"not YYYYMMDD: {value!r}")
    try:
        return date(int(text[0:4]), int(text[4:6]), int(text[6:8])).isoformat()
    except ValueError as exc:
        raise TransformationError("ERR-MAP-002", f"invalid calendar date {value!r}") from exc


# Amounts

# Number of decimal places per currency (ISO 4217)
CURRENCY_DECIMALS = {"INR": 2, "USD": 2, "EUR": 2, "GBP": 2, "JPY": 0, "KWD": 3, "BHD": 3}


def round_amount(amount: Decimal | str, currency: str) -> Decimal:
    """Round to the currency's decimal places using banker's rounding (half-even)."""
    if currency not in CURRENCY_DECIMALS:
        raise TransformationError("ERR-MAP-004", f"unknown ISO 4217 code {currency!r}")
    step = Decimal(1).scaleb(-CURRENCY_DECIMALS[currency])
    return Decimal(str(amount)).quantize(step, rounding=ROUND_HALF_EVEN)


# Retries and idempotency

def backoff_wait(
    attempt: int,
    base: float = 2.0,
    cap: float = 300.0,
    rng: Callable[[float, float], float] = random.uniform,
) -> float:
    """Seconds to wait before retry number `attempt` (starting at 1).

    A random value between `base` and `base * 2^attempt`, never more than `cap`.
    """
    if attempt < 1:
        raise ValueError("attempt starts at 1")
    upper = base * (2 ** attempt)
    return min(cap, rng(base, upper))


def idempotency_key(domain: str, business_key: str, change_seq: str | int) -> str:
    """SHA-256 key that is the same every time the same version of a record is sent."""
    raw = f"S4H|{domain}|{business_key}|{change_seq}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# GSTIN (Indian GST registration number)

_GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")


def gstin_check_char(first_14: str) -> str:
    """Check character (15th) of a GSTIN, computed from the first 14 characters (mod-36 rule)."""
    total = 0
    for position, char in enumerate(first_14):
        product = _GSTIN_CHARS.index(char) * (2 if position % 2 else 1)
        total += product // 36 + product % 36
    return _GSTIN_CHARS[(36 - total % 36) % 36]


def is_valid_gstin(value: str) -> bool:
    """True when `value` has the GSTIN format (DQ-007) and the right check character (DQ-008)."""
    return bool(GSTIN_PATTERN.fullmatch(value)) and gstin_check_char(value[:14]) == value[14]
