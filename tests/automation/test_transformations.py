"""Unit-level automation for D7 functional/reconciliation scenarios.

Run:  python -m pytest -v tests/automation
Traces: TST-FUN-001 (keys), TST-FUN-002 (currency rounding), TST-FUN-005 (fiscal periods),
        TST-FUN-011 (GSTIN), TST-FIN-004 (invalid dates -> ERR-MAP-002),
        TST-REC-001 (INR 1.50 break), TST-FIN-002 (backoff), TST-FIN-009 (idempotency).
Error codes follow the D4 registry (docs/D4_Error_Handling_Retry_Framework_v1.md).
"""
from __future__ import annotations

import random
from decimal import Decimal

import pytest

from sim.common.transforms import (
    TransformationError,
    backoff_wait,
    document_key,
    fiscal_period_to_calendar,
    idempotency_key,
    line_key,
    round_amount,
    sap_date_to_iso,
)
from tests.automation.finance_checks import (
    check_amount_precision,
    check_debit_credit_balance,
    gst_supply_type,
    gstin_check_digit,
    implied_exchange_rate,
    invert_gdatu,
    validate_gstin,
)


# --------------------------------------------------------------------------- TST-FUN-005
@pytest.mark.parametrize(
    "period, cal_year, cal_month",
    [
        (1, 2025, 4), (2, 2025, 5), (3, 2025, 6), (4, 2025, 7), (5, 2025, 8), (6, 2025, 9),
        (7, 2025, 10), (8, 2025, 11), (9, 2025, 12), (10, 2026, 1), (11, 2026, 2), (12, 2026, 3),
    ],
)
def test_regular_periods_map_to_calendar(period, cal_year, cal_month):
    fp = fiscal_period_to_calendar(2025, period)
    assert (fp.calendarYear, fp.calendarMonth) == (cal_year, cal_month)
    assert fp.fiscalYear == "FY2025-26"
    assert fp.isSpecialPeriod is False and fp.adjustmentPeriod is None


@pytest.mark.parametrize("period", [13, 14, 15, 16])
def test_special_periods_map_to_march_with_flag(period):
    fp = fiscal_period_to_calendar(2025, period)
    assert (fp.calendarYear, fp.calendarMonth) == (2026, 3)
    assert fp.isSpecialPeriod is True
    assert fp.adjustmentPeriod == period
    assert fp.fiscalPeriod == 12          # MAP-GL-011: reported in period 12 with flag


def test_fiscal_year_label_century_rollover():
    assert fiscal_period_to_calendar(2099, 1).fiscalYear == "FY2099-00"


@pytest.mark.parametrize("period", [0, 17, -1])
def test_invalid_period_rejected(period):
    with pytest.raises(TransformationError) as exc:
        fiscal_period_to_calendar(2025, period)
    assert exc.value.error_code == "ERR-MAP-012"


# --------------------------------------------------------------------------- MAP-GL-001
@pytest.mark.parametrize(
    "bukrs, gjahr, belnr, expected",
    [
        ("MC01", "2025", "0100000123", "MC01-2025-100000123"),
        ("MC02", 2024, "1900000001", "MC02-2024-1900000001"),
        ("MC03", "2025", "0000000042", "MC03-2025-42"),
        ("MC01", "2025", " 0000012345 ", "MC01-2025-12345"),
        ("MC01", "2025", "0000000000", "MC01-2025-0"),
    ],
)
def test_document_key(bukrs, gjahr, belnr, expected):
    assert document_key(bukrs, gjahr, belnr) == expected


def test_line_key_appends_buzei_as_numc3():
    assert line_key("MC01", "2025", "0100000123", "001") == "MC01-2025-100000123-001"
    assert line_key("MC01", "2025", "0100000123", 2) == "MC01-2025-100000123-002"


def test_line_key_rejects_non_numeric_buzei():
    with pytest.raises(TransformationError) as exc:
        line_key("MC01", "2025", "1", "A1")
    assert exc.value.error_code == "ERR-MAP-001"


@pytest.mark.parametrize("bukrs, gjahr, belnr", [("", "2025", "1"), ("MC01", "", "1"), ("MC01", "2025", None)])
def test_document_key_missing_part_is_err_map_001(bukrs, gjahr, belnr):
    with pytest.raises(TransformationError) as exc:
        document_key(bukrs, gjahr, belnr)
    assert exc.value.error_code == "ERR-MAP-001"


# --------------------------------------------------------------------------- dates
@pytest.mark.parametrize(
    "sap, iso",
    [("20250415", "2025-04-15"), ("20240229", "2024-02-29"), ("20260331", "2026-03-31"),
     ("00000000", None), ("", None), (None, None)],
)
def test_sap_date_to_iso(sap, iso):
    assert sap_date_to_iso(sap) == iso


@pytest.mark.parametrize("bad", ["20250230", "20251301", "2025-04-15", "15042025X", "2025041"])
def test_invalid_sap_date_raises_err_map_002(bad):
    with pytest.raises(TransformationError) as exc:
        sap_date_to_iso(bad)
    assert exc.value.error_code == "ERR-MAP-002"


def test_gdatu_inversion_roundtrip():
    assert invert_gdatu("20250415") == "79749584"
    assert invert_gdatu(invert_gdatu("20250415")) == "20250415"


# --------------------------------------------------------------------------- GSTIN (TST-FUN-011)
@pytest.mark.parametrize(
    "gstin",
    ["27AAPFU0939F1ZV", "27AAACM1234A1Z8", "24AAACM1234A1ZE", "33AAACM1234A1ZF"],
)
def test_valid_gstin(gstin):
    assert validate_gstin(gstin)


@pytest.mark.parametrize(
    "gstin",
    [
        "27AAACM1234A1Z9",    # wrong check digit
        "27AAACM1234A1Y8",    # 14th char must be Z
        "27AAACM1234A0Z8",    # 13th char cannot be 0
        "2AAACM1234A1Z8",     # too short
        "00AAACM1234A1Z8",    # invalid state code
        "27aaacm1234a1z8x",   # too long
        "",
        None,
    ],
)
def test_invalid_gstin(gstin):
    assert not validate_gstin(gstin)


def test_gstin_format_only_mode_skips_checksum():
    assert validate_gstin("27AAACM1234A1Z9", verify_checksum=False)


def test_synthetic_vendor_set_has_15_percent_invalid():
    """Mirrors the D7 test data rule: 15% of 1,000 vendors carry an invalid GSTIN."""
    rnd = random.Random(493560)
    vendors = []
    for i in range(1000):
        body = f"27AAACV{i:04d}A1Z"
        good = body + gstin_check_digit(body)
        vendors.append(good if i % 20 >= 3 else good[:-1] + ("0" if good[-1] != "0" else "1"))
    rnd.shuffle(vendors)
    invalid = sum(not validate_gstin(v) for v in vendors)
    assert invalid == 150


def test_gst_supply_type():
    assert gst_supply_type("27AAACM1234A1Z8", "27AAPFU0939F1ZV") == "INTRA_STATE"
    assert gst_supply_type("27AAACM1234A1Z8", "33AAACM1234A1ZF") == "INTER_STATE"


# --------------------------------------------------------------------------- balance (TST-REC-001)
def test_balanced_document():
    lines = [
        {"DRCRK": "S", "HSL": "100000.00"},
        {"DRCRK": "S", "HSL": "18000.00"},
        {"DRCRK": "H", "HSL": "-118000.00"},
    ]
    r = check_debit_credit_balance(lines)
    assert r.balanced and r.variance == Decimal("0.00")
    assert r.debit == r.credit == Decimal("118000.00")


def test_inr_1_50_discrepancy_detected():
    lines = [{"DRCRK": "S", "HSL": "24178934230"}, {"DRCRK": "H", "HSL": "-24178934228.50"}]
    r = check_debit_credit_balance(lines)
    assert not r.balanced
    assert r.variance == Decimal("1.50")


def test_invalid_drcrk_rejected():
    with pytest.raises(TransformationError):
        check_debit_credit_balance([{"DRCRK": "X", "HSL": "1"}])


# --------------------------------------------------------------------------- rounding (TST-FUN-002)
@pytest.mark.parametrize(
    "amount, ccy, expected",
    [("10.125", "INR", "10.12"), ("10.135", "INR", "10.14"), ("1234.5", "JPY", "1234"),
     ("1235.5", "JPY", "1236"), ("1.2345", "KWD", "1.234"), ("99.995", "USD", "100.00")],
)
def test_round_half_even(amount, ccy, expected):
    assert round_amount(amount, ccy) == Decimal(expected)


def test_unknown_currency_is_err_map_004():
    with pytest.raises(TransformationError) as exc:
        round_amount("1.00", "RS")
    assert exc.value.error_code == "ERR-MAP-004"


def test_implied_rate_usd():
    # 1,000 USD posted at 83.45 INR -> HSL 83,450.00
    assert implied_exchange_rate("83450.00", "1000.00") == Decimal("83.45000")
    assert implied_exchange_rate("-83450.00", "-1000.00") == Decimal("83.45000")


def test_implied_rate_division_by_zero_is_err_map_006():
    with pytest.raises(TransformationError) as exc:
        implied_exchange_rate("100.00", "0")
    assert exc.value.error_code == "ERR-MAP-006"


def test_amount_precision_guard():
    assert check_amount_precision("9999999999999.995") == Decimal("10000000000000.00")
    with pytest.raises(TransformationError) as exc:
        check_amount_precision("1E21")
    assert exc.value.error_code == "ERR-MAP-011"


# --------------------------------------------------------------------------- backoff (TST-FIN-002)
@pytest.mark.parametrize("attempt", [1, 2, 3, 4, 5])
def test_backoff_within_bounds(attempt):
    rnd = random.Random(attempt)
    for _ in range(200):
        w = backoff_wait(attempt, rng=rnd.uniform)
        assert 2.0 <= w <= min(300.0, 2.0 * 2 ** attempt)


def test_backoff_capped_at_300s():
    assert backoff_wait(10, rng=lambda lo, hi: hi) == 300.0
    assert backoff_wait(8, rng=lambda lo, hi: hi) == 300.0   # 2*2^8 = 512 -> 300


def test_backoff_upper_bounds_sequence():
    uppers = [backoff_wait(a, rng=lambda lo, hi: hi) for a in range(1, 6)]
    assert uppers == [4.0, 8.0, 16.0, 32.0, 64.0]


def test_backoff_rejects_attempt_zero():
    with pytest.raises(ValueError):
        backoff_wait(0)


# --------------------------------------------------------------------------- idempotency (TST-FIN-009)
def test_idempotency_key_deterministic_and_distinct():
    k1 = idempotency_key("gl", "MC01-2025-100000123-1", 1)
    k2 = idempotency_key("gl", "MC01-2025-100000123-1", 1)
    k3 = idempotency_key("gl", "MC01-2025-100000123-1", 2)
    assert k1 == k2 and k1 != k3
    assert len(k1) == 64 and all(c in "0123456789abcdef" for c in k1)
