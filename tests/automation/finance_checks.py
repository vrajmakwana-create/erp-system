"""Finance check functions that the test plan (D7) describes but the GL pipeline does not call.

They live here, next to their tests, so the pipeline code in sim/ contains only what it runs.
They raise the same TransformationError as sim/common/transforms.py.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Iterable, Mapping, Optional

from sim.common.transforms import TransformationError

# GSTIN (Indian GST registration number)

GSTIN_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
GSTIN_CHARACTERS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin_check_digit(first_14: str) -> str:
    """The 15th character of a GSTIN: base-36 checksum with weights 1, 2, 1, 2, ..."""
    total = 0
    for position, char in enumerate(first_14):
        weight = 2 if position % 2 else 1
        product = GSTIN_CHARACTERS.index(char) * weight
        total += product // 36 + product % 36
    return GSTIN_CHARACTERS[(36 - total % 36) % 36]


def validate_gstin(gstin: Optional[str], verify_checksum: bool = True) -> bool:
    """True if the GSTIN has the right format, a valid state code (01-38, 97, 99) and check digit."""
    if not gstin:
        return False
    gstin = gstin.strip().upper()
    if not GSTIN_PATTERN.fullmatch(gstin):
        return False
    state = int(gstin[:2])
    if not (1 <= state <= 38 or state in (97, 99)):
        return False
    if not verify_checksum:
        return True
    return gstin_check_digit(gstin[:14]) == gstin[14]


def gst_supply_type(supplier_gstin: str, recipient_gstin: str) -> str:
    """Same state -> INTRA_STATE (CGST + SGST), different states -> INTER_STATE (IGST)."""
    return "INTRA_STATE" if supplier_gstin[:2] == recipient_gstin[:2] else "INTER_STATE"


# Dates

def invert_gdatu(yyyymmdd: str) -> str:
    """SAP table TCURR stores dates as 99999999 - YYYYMMDD. Applying this twice gives the input back."""
    if not re.fullmatch(r"\d{8}", yyyymmdd):
        raise TransformationError("ERR-MAP-002", f"not an 8 digit date: {yyyymmdd!r}")
    return f"{99999999 - int(yyyymmdd):08d}"


# Amounts

@dataclass(frozen=True)
class BalanceResult:
    debit: Decimal
    credit: Decimal
    variance: Decimal
    balanced: bool


def check_debit_credit_balance(
    lines: Iterable[Mapping[str, object]], tolerance: Decimal = Decimal("0.00")
) -> BalanceResult:
    """Total debits (DRCRK "S") and credits (DRCRK "H") of SAP lines like {"DRCRK": "S", "HSL": "10.00"}.

    SAP stores credits as negative amounts, so absolute values are compared.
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


def implied_exchange_rate(amount_lc: Decimal | str, amount_tc: Decimal | str) -> Decimal:
    """Local amount / transaction amount, to 5 decimals. A zero transaction amount raises ERR-MAP-006."""
    local, transaction = Decimal(str(amount_lc)), Decimal(str(amount_tc))
    if transaction == 0:
        raise TransformationError("ERR-MAP-006", "division by zero: transaction amount is 0")
    return (local / transaction).copy_abs().quantize(Decimal("0.00001"), rounding=ROUND_HALF_EVEN)


def check_amount_precision(amount: Decimal | str, integer_digits: int = 21) -> Decimal:
    """Make sure the amount fits DECIMAL(23,2), otherwise raise ERR-MAP-011."""
    value = Decimal(str(amount))
    if value.copy_abs() >= Decimal(10) ** integer_digits:
        raise TransformationError("ERR-MAP-011", f"amount {amount} exceeds DECIMAL(23,2)")
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
