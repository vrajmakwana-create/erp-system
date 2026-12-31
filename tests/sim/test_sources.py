"""Tests for the mock SAP sources SRC-002 to SRC-012.

Unit tests check the generators against the entity schemas of api/API_SAP_Source.yaml (field names and
order, required fields, patterns, lengths, enums) and against business rules. API tests check the OData
endpoints: paging, delta tokens, the full extraction of SRC-011, the company code filter and auth.
"""
from __future__ import annotations

import random
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from sim.common.config import get_settings
from sim.mock_sap import source_generators as gen
from sim.mock_sap.sources import SOURCES, find_source

SPEC = Path(__file__).resolve().parents[2] / "api" / "API_SAP_Source.yaml"
TODAY = date(2026, 12, 23)
SCHEMAS = {
    "SRC-002": "SupplierOpenItem", "SRC-003": "CustomerOpenItem", "SRC-004": "CostCenter",
    "SRC-005": "ProfitCenter", "SRC-006": "MaterialLedgerValuation", "SRC-007": "PurchaseOrderItem",
    "SRC-008": "SalesOrderItem", "SRC-009": "FixedAssetValue", "SRC-010": "BankStatementItem",
    "SRC-011": "COBudgetActual", "SRC-012": "MaterialStock",
}


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1].replace("''", "'")
    return value


def _read_schema(name: str) -> tuple[dict[str, dict], list[str]]:
    """Properties (name -> type/pattern/maxLength/enum) and required fields of one schema in the spec.

    A small reader for the fixed layout of the spec file, so the tests need no YAML library.
    """
    lines = SPEC.read_text(encoding="utf-8").splitlines()
    start = lines.index(f"    {name}:")
    properties: dict[str, dict] = {}
    required: list[str] = []
    section, current, in_enum = None, None, False
    for line in lines[start + 1:]:
        if re.match(r"^ {4}\S", line):
            break  # next schema
        if section == "required" and line.startswith("      - "):
            required.append(line[8:].strip())
            continue
        if line.startswith("      ") and not line.startswith("       "):
            section = line.strip().rstrip(":")
            continue
        if section == "properties":
            match = re.match(r"^ {8}(\w+):$", line)
            if match:
                current, in_enum = match.group(1), False
                properties[current] = {}
                continue
            attribute = re.match(r"^ {10}(\w+):\s*(.*)$", line)
            if attribute and current:
                key, value = attribute.groups()
                in_enum = key == "enum"
                if key in ("type", "pattern", "maxLength", "example"):
                    properties[current][key] = _unquote(value)
                elif in_enum:
                    properties[current]["enum"] = []
            elif in_enum and re.match(r"^ {10}- ", line):
                properties[current]["enum"].append(_unquote(line[12:]))
    properties.pop("__metadata", None)
    return properties, required


def _run(source_id: str, rounds: int = 3, count: int = 15, seed: int = 7) -> tuple[list[list[dict]], list[dict]]:
    """Call a generator several times like the app does; return all groups and the final current image."""
    source = SOURCES[source_id]
    rng = random.Random(seed)
    current: dict[str, dict] = {}
    all_groups: list[list[dict]] = []
    for _ in range(rounds):
        context = gen.GenContext(rng, TODAY, "20261223051500", ["MC01", "MC02", "MC03"])
        groups = source.generate(context, list(current.values()), count)
        for group in groups:
            for record in group:
                current[source.entity_key(record)] = record
        all_groups.extend(groups)
    return all_groups, list(current.values())


@pytest.mark.parametrize("source_id", sorted(SCHEMAS))
def test_records_match_the_api_schema(source_id):
    properties, required = _read_schema(SCHEMAS[source_id])
    assert properties and required, "schema not found in the spec"
    groups, _ = _run(source_id)
    records = [record for group in groups for record in group]
    assert records
    for record in records:
        assert list(record) == list(properties), "fields or field order differ from the spec"
        for field in required:  # may be empty only where the spec example is empty (BWTAR: no split valuation)
            assert record[field] not in ("", None) or properties[field].get("example") == "", field
        for field, rules in properties.items():
            value = record[field]
            if rules.get("type") == "integer":
                assert isinstance(value, int), field
                continue
            assert isinstance(value, str), field
            if "maxLength" in rules:
                assert len(value) <= int(rules["maxLength"]), (field, value)
            if "enum" in rules:
                assert value in rules["enum"], (field, value)
            if "pattern" in rules and value:  # empty means "not set" (for example BELNR of an unposted line)
                assert re.fullmatch(rules["pattern"], value), (field, value)


@pytest.mark.parametrize("source_id", sorted(SCHEMAS))
def test_generators_are_deterministic(source_id):
    assert _run(source_id, seed=11) == _run(source_id, seed=11)


@pytest.mark.parametrize("source_id", sorted(SCHEMAS))
def test_keys_are_unique_within_a_group(source_id):
    source = SOURCES[source_id]
    groups, _ = _run(source_id)
    for group in groups:
        keys = [source.entity_key(record) for record in group]
        assert len(keys) == len(set(keys))


def test_supplier_invoice_amount_is_net_plus_gst_minus_tds():
    _, items = _run("SRC-002")
    invoices = [item for item in items if item["BLART"] == "KR" and item["LAND1"] == "IN"]
    assert invoices
    for item in invoices:
        gst = sum(Decimal(item[field]) for field in ("ZZ_CGST_HSL", "ZZ_SGST_HSL", "ZZ_IGST_HSL"))
        net = Decimal(item["DMBTR"]) + Decimal(item["QBSHB"]) - gst
        assert abs(gst - net * Decimal("0.18")) <= Decimal("0.01")
        assert Decimal(item["QBSHB"]) in (Decimal("0"), (net * Decimal("0.02")).quantize(Decimal("0.01")))


def test_payments_clear_their_invoice():
    for source_id, invoice_type in (("SRC-002", "KR"), ("SRC-003", "DR")):
        _, items = _run(source_id, rounds=4, count=20)
        payments = {(item["BUKRS"], item["BELNR"]): item for item in items if item["BLART"] in ("KZ", "DZ")}
        cleared = [item for item in items if item["BLART"] == invoice_type and item["ZZ_ITEMSTATUS"] == "C"]
        assert cleared and len(cleared) == len(payments)
        for invoice in cleared:
            payment = payments[(invoice["BUKRS"], invoice["AUGBL"])]
            assert payment["DMBTR"] == invoice["DMBTR"] and payment["SHKZG"] != invoice["SHKZG"]
            assert payment["AUGBL"] == invoice["AUGBL"] and payment["ZZ_ITEMSTATUS"] == "C"


def test_bank_statements_balance_and_chain():
    groups, _ = _run("SRC-010", rounds=2, count=6)
    closing_by_company: dict[str, str] = {}
    for statement in groups:
        first = statement[0]
        moves = sum(Decimal(line["KWBTR"]) * (1 if line["EPVOZ"] == "H" else -1) for line in statement)
        assert Decimal(first["SSBTR"]) + moves == Decimal(first["ESBTR"])
        assert len({line["AZNUM"] for line in statement}) == 1
        if first["BUKRS"] in closing_by_company:
            assert first["SSBTR"] == closing_by_company[first["BUKRS"]]
        closing_by_company[first["BUKRS"]] = first["ESBTR"]


def test_fixed_asset_values_add_up():
    _, rows = _run("SRC-009", rounds=1, count=2)
    by_asset = defaultdict(list)
    for row in rows:
        by_asset[(row["BUKRS"], row["ANLN1"])].append(row)
    for asset_rows in by_asset.values():
        asset_rows.sort(key=lambda row: row["PERAF"])
        start = Decimal(asset_rows[0]["KANSW"]) + Decimal(asset_rows[0]["KNAFA"])
        year_to_date = Decimal("0")
        for row in asset_rows:
            year_to_date += Decimal(row["NAFAZ"])
            assert Decimal(row["ZZ_NBV"]) == start + year_to_date
            assert Decimal(row["ZZ_NBV"]) >= 0
    # 9 periods (April to December) for each of the 6 register assets capitalised before April
    vmc = by_asset[("MC01", "000010000123")]
    assert [row["PERAF"] for row in vmc] == [f"{p:03d}" for p in range(1, 10)]
    assert vmc[0]["NAFAZ"] == "-70833.33"


def test_budget_has_plan_for_the_year_and_actual_to_date():
    _, rows = _run("SRC-011", rounds=1, count=0)
    plan = [row for row in rows if row["WRTTP"] == "01"]
    actual = [row for row in rows if row["WRTTP"] == "04"]
    centres, elements = len(gen.COST_CENTRE_MASTER), len(gen.BUDGET_ELEMENTS)
    assert len(plan) == centres * elements * 12
    assert len(actual) == centres * elements * 9  # periods 001-009 in December
    assert all(row["OBJNR"] == f"KSMCCA{row['KOSTL']}" for row in rows)


def test_master_data_loads_once_then_changes():
    groups, centres = _run("SRC-004", rounds=2, count=5)
    assert len(groups[0]) == len(gen.COST_CENTRE_MASTER)  # first group = initial load
    assert all(len(group) == 1 for group in groups[1:])
    assert {"C", "U"} == {record["ODQ_CHANGEMODE"] for group in groups for record in group}
    assert all(centre["ZZ_HIER_LEVEL"] == centre["ZZ_HIER_PATH"].count("/") + 2 for centre in centres)


def test_find_source_by_id_or_name():
    assert find_source("src-007") is find_source("po") is SOURCES["SRC-007"]
    assert find_source("gl") is None


# API tests against the in-process mock SAP


def _sap_client() -> httpx.AsyncClient:
    settings = get_settings()
    return httpx.AsyncClient(base_url=settings.sap_base_url, timeout=60,
                             auth=(settings.sap_user, settings.sap_password))


async def _read_all(client: httpx.AsyncClient, path: str, params: dict) -> tuple[list[dict], str | None]:
    """Follow __next links; return all results and the __delta link of the last page."""
    results: list[dict] = []
    response = await client.get(path, params=params)
    while True:
        response.raise_for_status()
        page = response.json()["d"]
        results.extend(page["results"])
        if "__next" not in page:
            return results, page.get("__delta")
        skiptoken = page["__next"].split("$skiptoken=")[1]
        response = await client.get(path, params={"$skiptoken": skiptoken, "$top": params.get("$top", 50000)})


async def test_every_source_serves_its_generated_records(clean):
    async with _sap_client() as client:
        generated = (await client.post("/admin/sources/generate", json={"count": 8, "seed": 3})).json()["sources"]
        assert set(generated) == set(SCHEMAS)
        stats = (await client.get("/admin/stats")).json()["sources"]
        for source in SOURCES.values():
            results, delta = await _read_all(client, source.path, {"$top": 7, "$inlinecount": "allpages"})
            # delta sources return every stored version; the full source only the current rows
            expected = generated[source.source_id]["records" if source.delta else "created"]
            assert len(results) == expected == stats[source.source_id]["rows"]
            entity = results[0]
            assert entity["__metadata"]["type"] == source.entity_type
            assert entity["__metadata"]["id"].endswith(f"{source.path}({source.entity_key(entity)})")
            assert (delta is not None) == source.delta


async def test_delta_returns_only_new_changes(clean):
    async with _sap_client() as client:
        await client.post("/admin/sources/generate", json={"sources": ["po"], "count": 5, "seed": 1})
        path = SOURCES["SRC-007"].path
        first, delta_link = await _read_all(client, path, {})
        token = delta_link.split("!deltatoken=")[1]
        empty, same_link = await _read_all(client, path, {"!deltatoken": token})
        assert empty == [] and same_link == delta_link

        await client.post("/admin/sources/generate", json={"sources": ["po"], "count": 5, "seed": 2})
        changes, _ = await _read_all(client, path, {"!deltatoken": token})
        assert changes and all(item["ODQ_CHANGEMODE"] in ("C", "U") for item in changes)
        first_keys = {SOURCES["SRC-007"].entity_key(item) for item in first}
        new_keys = {SOURCES["SRC-007"].entity_key(item) for item in changes if item["ODQ_CHANGEMODE"] == "C"}
        assert new_keys and not new_keys & first_keys
        updated = [item for item in changes if item["ODQ_CHANGEMODE"] == "U"]
        assert all(SOURCES["SRC-007"].entity_key(item) in first_keys | new_keys for item in updated)


async def test_full_source_rejects_delta_and_upserts(clean):
    async with _sap_client() as client:
        body = {"sources": ["SRC-011"], "count": 0, "seed": 1}
        first = (await client.post("/admin/sources/generate", json=body)).json()["sources"]["SRC-011"]
        second = (await client.post("/admin/sources/generate", json={**body, "count": 4})).json()["sources"]["SRC-011"]
        assert second["created"] == 0 and second["changed"] == 4
        path = SOURCES["SRC-011"].path
        rows, delta = await _read_all(client, path, {"$top": 100})
        assert len(rows) == first["records"] and delta is None
        response = await client.get(path, params={"!deltatoken": "'D000000000001'"})
        assert response.status_code == 400


async def test_company_code_filter_and_auth(clean):
    async with _sap_client() as client:
        await client.post("/admin/sources/generate", json={"sources": ["so", "bank"], "count": 10, "seed": 5})
        orders, _ = await _read_all(client, SOURCES["SRC-008"].path, {"$filter": "BUKRS_VF eq 'MC02'"})
        assert orders and {order["BUKRS_VF"] for order in orders} == {"MC02"}
        lines, _ = await _read_all(client, SOURCES["SRC-010"].path, {"$filter": "BUKRS eq 'MC03'"})
        assert {line["BUKRS"] for line in lines} <= {"MC03"}
    async with httpx.AsyncClient(base_url=get_settings().sap_base_url) as anonymous:
        assert (await anonymous.get(SOURCES["SRC-002"].path)).status_code == 401


async def test_unknown_source_is_rejected(clean):
    async with _sap_client() as client:
        response = await client.post("/admin/sources/generate", json={"sources": ["payroll"]})
        assert response.status_code == 422
