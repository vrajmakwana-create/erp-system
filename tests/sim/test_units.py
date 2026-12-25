"""Unit tests for the simulation building blocks (no database, no HTTP)."""
from __future__ import annotations

import json
import random
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from sim.common.time_windows import (
    extraction_block_reason, in_finsight_maintenance, in_sap_batch_window, in_sap_maintenance,
)
from sim.common.resilience import CircuitBreaker
from sim.contracts import JournalEntry
from sim.loader.worker import _chunks, to_wire
from sim.mock_sap import generator as gen
from sim.transformer.dq import apply_fixes, check_document, route
from sim.transformer.mapping import map_document

UTC = timezone.utc
TODAY = date(2026, 12, 23)


def ist(y, m, d, hh, mm):  # IST wall clock -> aware UTC
    from sim.common.time_windows import IST
    return datetime(y, m, d, hh, mm, tzinfo=IST).astimezone(UTC)


# ----------------------------------------------------------------------------- time windows (TST-NFR-007)
@pytest.mark.parametrize("hh, mm, blocked", [(0, 59, False), (1, 0, True), (4, 29, True), (4, 30, False)])
def test_sap_batch_window(hh, mm, blocked):
    assert in_sap_batch_window(ist(2026, 12, 23, hh, mm)) is blocked


def test_sap_maintenance_second_and_fourth_saturday():
    assert in_sap_maintenance(ist(2026, 12, 12, 22, 0))      # 2nd Saturday 22:00
    assert in_sap_maintenance(ist(2026, 12, 13, 5, 59))      # following Sunday 05:59
    assert not in_sap_maintenance(ist(2026, 12, 13, 6, 0))
    assert in_sap_maintenance(ist(2026, 12, 26, 23, 0))      # 4th Saturday
    assert not in_sap_maintenance(ist(2026, 12, 19, 23, 0))  # 3rd Saturday
    assert not in_sap_maintenance(ist(2026, 12, 5, 23, 0))   # 1st Saturday


def test_finsight_maintenance_first_sunday():
    assert in_finsight_maintenance(ist(2026, 12, 6, 2, 0))
    assert not in_finsight_maintenance(ist(2026, 12, 6, 6, 0))
    assert not in_finsight_maintenance(ist(2026, 12, 13, 3, 0))


def test_odp_min_interval():
    now = ist(2026, 12, 23, 10, 0)
    assert extraction_block_reason(now, ist(2026, 12, 23, 9, 45), 30) == "odp_min_interval"
    assert extraction_block_reason(now, ist(2026, 12, 23, 9, 30), 30) is None


# ----------------------------------------------------------------------------- circuit breaker (D4)
class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_breaker_opens_after_5_consecutive_failures_and_closes_after_3_probes():
    clk = Clock()
    cb = CircuitBreaker("cb-test", clock=clk)
    for _ in range(4):
        cb.record_failure()
    assert cb.state == "closed"
    cb.record_failure()
    assert cb.state == "open" and not cb.allow()
    clk.t = 60
    assert cb.state == "half_open"
    assert [cb.allow() for _ in range(4)] == [True, True, True, False]
    for _ in range(3):
        cb.record_success()
    assert cb.state == "closed"


def test_breaker_failure_in_half_open_doubles_open_time():
    clk = Clock()
    cb = CircuitBreaker("cb-test", clock=clk)
    cb.force_open("TENANT_LOCKED")
    clk.t = 60
    assert cb.allow()
    cb.record_failure()
    clk.t = 60 + 119
    assert cb.state == "open"
    clk.t = 60 + 120
    assert cb.state == "half_open"


def test_breaker_ratio_trip():
    cb = CircuitBreaker("cb-test", clock=Clock())
    for i in range(10):
        (cb.record_failure if i % 2 else cb.record_success)()
    assert cb.state == "open"  # 5 of 10 failed = 50%


# ----------------------------------------------------------------------------- generator + DQ rules (D5)
def make_doc(seed: int, template: str, bad_kind: str | None = None, special: bool = False, fx: bool = False):
    rng = random.Random(seed)
    budat, bldat, gjahr, poper = gen.plan_dates(rng, TODAY, bad_kind or "", special)
    header = gen.header_for(rng, rng.choice(["MC01", "MC02", "MC03"]), gjahr, 100000000 + seed, template,
                            budat, bldat, poper, fx)
    lines = gen.build_document(rng, header, template, bad_kind=bad_kind, inter_state=seed % 2 == 0)
    for ln in lines:
        ln["ZZ_CHANGE_SEQ"] = str(seed)
    return lines


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("template", gen.TEMPLATES)
def test_clean_documents_pass_all_rules_and_balance(seed, template):
    lines = make_doc(seed, template, special=template == "general_journal" and seed % 5 == 0, fx=seed % 3 == 0)
    assert sum(Decimal(ln["HSL"]) for ln in lines) == 0
    findings = apply_fixes(lines) + check_document(lines, TODAY)
    assert route(findings) == "LOAD", [f.as_dict() for f in findings]


@pytest.mark.parametrize("seed", [2, 3])  # even seed: inter-state invoice, odd: intra-state
@pytest.mark.parametrize("kind, rule", sorted(gen.BAD_KINDS.items()))
def test_each_defect_is_caught_by_its_rule(kind, rule, seed):
    template = "vendor_invoice"
    lines = make_doc(seed, template, bad_kind=kind)
    findings = apply_fixes(lines) + check_document(lines, TODAY)
    assert route(findings) == "BEQ"
    assert {f.rule for f in findings if f.action == "BLOCK"} == {rule}


def test_currency_typo_is_fixed_not_rejected():
    lines = make_doc(5, "general_journal")
    for ln in lines:
        ln["RHCUR"] = "Rs"
    findings = apply_fixes(lines) + check_document(lines, TODAY)
    assert route(findings) == "LOAD" and lines[0]["RHCUR"] == "INR"
    assert any(f.rule == "DQ-006" and f.action == "FIX" for f in findings)


def test_unknown_company_code_goes_to_dlq():
    lines = make_doc(6, "general_journal")
    for ln in lines:
        ln["RBUKRS"] = "MC09"
    assert route(check_document(lines, TODAY)) == "DLQ"


# ----------------------------------------------------------------------------- mapping (MAP-GL-*)
def _map(lines):
    doc = {"lines": lines, "extractedAt": "2026-12-23T05:00:00Z"}
    return map_document(doc, environment="DEV", batch_id="BATCH-GL-202612231030-001", message_id=42,
                        topic="sap.raw.gl.v1")


def test_vendor_invoice_mapping_gst_on_base_line():
    lines = make_doc(1, "vendor_invoice")  # odd seed: intra-state CGST + SGST
    records, warnings = _map(lines)
    assert not warnings
    jes = [r["journalEntry"] for r in records]
    base = [je for je in jes if je["gst"]]
    assert len(base) == 1 and base[0]["gst"]["cgst"] == base[0]["gst"]["sgst"] != "0.00"
    assert base[0]["gst"]["isItcEligible"] is True
    assert {je["taxComponent"] for je in jes if je["taxComponent"]} == {"CGST", "SGST"}
    assert jes[0]["documentType"] == "VENDOR_INVOICE" and jes[0]["accountClass"] == "LIABILITY"
    assert jes[0]["documentId"] == f"{lines[0]['RBUKRS']}-{lines[0]['GJAHR']}-100000001"
    assert jes[0]["lineItemId"].endswith("-001")
    assert jes[0]["lineage"]["kafkaOffset"] == "sap.raw.gl.v1:0:42"
    for je in jes:
        JournalEntry.model_validate(je)
    assert all(len(r["idempotencyKey"]) == 64 for r in records)


def test_special_period_maps_to_period_12_with_flag():
    lines = make_doc(10, "general_journal", special=True)
    je = _map(lines)[0][0]["journalEntry"]
    assert je["isSpecialPeriod"] and je["fiscalPeriod"] == 12 and 13 <= je["adjustmentPeriod"] <= 16
    assert je["calendarMonth"] == 3


def test_reversal_mapping():
    lines = make_doc(7, "general_journal")
    rev, upd = gen.build_reversal(lines, 100000999, TODAY, "20261223000000")
    for ln in rev + upd:
        ln["ZZ_CHANGE_SEQ"] = "99"
    je = _map(rev)[0][0]["journalEntry"]
    assert je["isReversal"] and je["reversedDocumentId"] == f"{lines[0]['RBUKRS']}-{lines[0]['GJAHR']}-100000007"
    assert _map(upd)[0][0]["journalEntry"]["isReversed"]
    assert sum(Decimal(r["HSL"]) for r in rev) == 0


# ----------------------------------------------------------------------------- loader helpers
def test_wire_amounts_round_trip_exactly():
    rec = {"idempotencyKey": "a" * 64, "changeType": "UPSERT",
           "journalEntry": {"amountLC": "-999999999.99", "amountTC": "0.10", "amountGC": "116000.05",
                            "gst": {"taxCode": "G1", "taxableValue": "100000.00", "cgst": "9000.01", "sgst": "9000.01",
                                    "igst": "0.00", "utgst": "0.00", "cess": "0.00", "isItcEligible": True}}}
    back = json.loads(json.dumps(to_wire(rec)), parse_float=Decimal)["journalEntry"]
    assert back["amountLC"] == Decimal("-999999999.99") and back["amountGC"] == Decimal("116000.05")
    assert back["gst"]["cgst"] == Decimal("9000.01") and back["gst"]["taxCode"] == "G1"


def test_chunks_never_split_a_document_and_respect_limit():
    msgs = [{"payload": {"records": [0] * n}} for n in (400, 400, 300, 1000, 2, 999)]
    chunks = _chunks(msgs, 1000)
    assert [sum(len(m["payload"]["records"]) for m in c) for c in chunks] == [800, 300, 1000, 2, 999]
