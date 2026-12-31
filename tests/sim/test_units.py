"""Unit tests for the simulation building blocks (no database, no HTTP).

Covers time windows, the circuit breaker, the SAP document generator with the data-quality rules,
SAP-to-FinSight mapping and the loader helpers.
"""
from __future__ import annotations

import json
import random
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from sim.common.time_windows import (
    IST, extraction_block_reason, in_finsight_maintenance, in_sap_batch_window, in_sap_maintenance,
)
from sim.common.resilience import CircuitBreaker
from sim.contracts import JournalEntry
from sim.loader.worker import _chunks, to_wire
from sim.mock_sap import generator as gen
from sim.transformer.dq import apply_fixes, check_document, route
from sim.transformer.mapping import map_document

UTC = timezone.utc
TODAY = date(2026, 12, 23)


def ist(year, month, day, hour, minute):
    """IST wall-clock time as an aware UTC datetime."""
    return datetime(year, month, day, hour, minute, tzinfo=IST).astimezone(UTC)


# Time windows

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


# Circuit breaker

class Clock:
    """Fake clock for the breaker; tests move time forward by setting `now`."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_breaker_opens_after_5_consecutive_failures_and_closes_after_3_probes():
    clock = Clock()
    breaker = CircuitBreaker("cb-test", clock=clock)
    for _ in range(4):
        breaker.record_failure()
    assert breaker.state == "closed"
    breaker.record_failure()
    assert breaker.state == "open" and not breaker.allow()
    clock.now = 60
    assert breaker.state == "half_open"
    assert [breaker.allow() for _ in range(4)] == [True, True, True, False]
    for _ in range(3):
        breaker.record_success()
    assert breaker.state == "closed"


def test_breaker_failure_in_half_open_doubles_open_time():
    clock = Clock()
    breaker = CircuitBreaker("cb-test", clock=clock)
    breaker.force_open("TENANT_LOCKED")
    clock.now = 60
    assert breaker.allow()
    breaker.record_failure()
    clock.now = 60 + 119
    assert breaker.state == "open"
    clock.now = 60 + 120
    assert breaker.state == "half_open"


def test_breaker_ratio_trip():
    breaker = CircuitBreaker("cb-test", clock=Clock())
    for i in range(10):
        if i % 2:
            breaker.record_failure()
        else:
            breaker.record_success()
    assert breaker.state == "open"  # 5 of 10 failed = 50%


# Generator and data-quality rules

def make_doc(seed: int, template: str, bad_kind: str | None = None, special: bool = False, fx: bool = False):
    """Build one generated SAP document (its lines), the same way mock SAP does."""
    rng = random.Random(seed)
    posting_date, document_date, fiscal_year, period = gen.plan_dates(rng, TODAY, bad_kind or "", special)
    company_code = rng.choice(["MC01", "MC02", "MC03"])
    header = gen.header_for(rng, company_code, fiscal_year, 100000000 + seed, template,
                            posting_date, document_date, period, fx)
    lines = gen.build_document(rng, header, template, bad_kind=bad_kind, inter_state=seed % 2 == 0)
    for line in lines:
        line["ZZ_CHANGE_SEQ"] = str(seed)
    return lines


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("template", gen.TEMPLATES)
def test_clean_documents_pass_all_rules_and_balance(seed, template):
    special = template == "general_journal" and seed % 5 == 0
    lines = make_doc(seed, template, special=special, fx=seed % 3 == 0)
    assert sum(Decimal(line["HSL"]) for line in lines) == 0
    findings = apply_fixes(lines) + check_document(lines, TODAY)
    assert route(findings) == "LOAD", [finding.as_dict() for finding in findings]


@pytest.mark.parametrize("seed", [2, 3])  # even seed: inter-state invoice, odd: intra-state
@pytest.mark.parametrize("kind, rule", sorted(gen.BAD_KINDS.items()))
def test_each_defect_is_caught_by_its_rule(kind, rule, seed):
    template = "vendor_invoice"
    lines = make_doc(seed, template, bad_kind=kind)
    findings = apply_fixes(lines) + check_document(lines, TODAY)
    assert route(findings) == "BEQ"
    assert {finding.rule for finding in findings if finding.action == "BLOCK"} == {rule}


def test_currency_typo_is_fixed_not_rejected():
    lines = make_doc(5, "general_journal")
    for line in lines:
        line["RHCUR"] = "Rs"
    findings = apply_fixes(lines) + check_document(lines, TODAY)
    assert route(findings) == "LOAD" and lines[0]["RHCUR"] == "INR"
    assert any(finding.rule == "DQ-006" and finding.action == "FIX" for finding in findings)


def test_unknown_company_code_goes_to_dlq():
    lines = make_doc(6, "general_journal")
    for line in lines:
        line["RBUKRS"] = "MC09"
    assert route(check_document(lines, TODAY)) == "DLQ"


# Mapping SAP lines to FinSight journal entries

def _map(lines):
    doc = {"lines": lines, "extractedAt": "2026-12-23T05:00:00Z"}
    return map_document(doc, environment="DEV", batch_id="BATCH-GL-202612231030-001", message_id=42,
                        topic="sap.raw.gl.v1")


def test_vendor_invoice_mapping_gst_on_base_line():
    lines = make_doc(1, "vendor_invoice")  # odd seed: intra-state CGST + SGST
    records, warnings = _map(lines)
    assert not warnings
    entries = [record["journalEntry"] for record in records]
    base = [entry for entry in entries if entry["gst"]]
    assert len(base) == 1 and base[0]["gst"]["cgst"] == base[0]["gst"]["sgst"] != "0.00"
    assert base[0]["gst"]["isItcEligible"] is True
    assert {entry["taxComponent"] for entry in entries if entry["taxComponent"]} == {"CGST", "SGST"}
    assert entries[0]["documentType"] == "VENDOR_INVOICE" and entries[0]["accountClass"] == "LIABILITY"
    assert entries[0]["documentId"] == f"{lines[0]['RBUKRS']}-{lines[0]['GJAHR']}-100000001"
    assert entries[0]["lineItemId"].endswith("-001")
    assert entries[0]["lineage"]["kafkaOffset"] == "sap.raw.gl.v1:0:42"
    for entry in entries:
        JournalEntry.model_validate(entry)
    assert all(len(record["idempotencyKey"]) == 64 for record in records)


def test_special_period_maps_to_period_12_with_flag():
    lines = make_doc(10, "general_journal", special=True)
    entry = _map(lines)[0][0]["journalEntry"]
    assert entry["isSpecialPeriod"] and entry["fiscalPeriod"] == 12 and 13 <= entry["adjustmentPeriod"] <= 16
    assert entry["calendarMonth"] == 3


def test_reversal_mapping():
    lines = make_doc(7, "general_journal")
    reversal_lines, updated_lines = gen.build_reversal(lines, 100000999, TODAY, "20261223000000")
    for line in reversal_lines + updated_lines:
        line["ZZ_CHANGE_SEQ"] = "99"
    entry = _map(reversal_lines)[0][0]["journalEntry"]
    original_id = f"{lines[0]['RBUKRS']}-{lines[0]['GJAHR']}-100000007"
    assert entry["isReversal"] and entry["reversedDocumentId"] == original_id
    assert _map(updated_lines)[0][0]["journalEntry"]["isReversed"]
    assert sum(Decimal(line["HSL"]) for line in reversal_lines) == 0


# Loader helpers

def test_wire_amounts_round_trip_exactly():
    gst = {"taxCode": "G1", "taxableValue": "100000.00", "cgst": "9000.01", "sgst": "9000.01",
           "igst": "0.00", "utgst": "0.00", "cess": "0.00", "isItcEligible": True}
    record = {"idempotencyKey": "a" * 64, "changeType": "UPSERT",
              "journalEntry": {"amountLC": "-999999999.99", "amountTC": "0.10", "amountGC": "116000.05",
                               "gst": gst}}
    decoded = json.loads(json.dumps(to_wire(record)), parse_float=Decimal)["journalEntry"]
    assert decoded["amountLC"] == Decimal("-999999999.99") and decoded["amountGC"] == Decimal("116000.05")
    assert decoded["gst"]["cgst"] == Decimal("9000.01") and decoded["gst"]["taxCode"] == "G1"


def test_chunks_never_split_a_document_and_respect_limit():
    messages = [{"payload": {"records": [0] * size}} for size in (400, 400, 300, 1000, 2, 999)]
    chunks = _chunks(messages, 1000)
    chunk_sizes = [sum(len(message["payload"]["records"]) for message in chunk) for chunk in chunks]
    assert chunk_sizes == [800, 300, 1000, 2, 999]
