"""Generates records for the mock SAP sources SRC-002 to SRC-012 (the GL source SRC-001 is in generator.py).

Every generator takes the current image of its source (the newest version of each record) and returns
the changes to store as a list of groups. One group is one business event, for example a posted invoice,
a new purchase order or one bank statement, and gets one change_seq, so a delta read never splits it.
New records carry ODQ_CHANGEMODE "C", changed records "U", both with ODQ_ENTITYCNTR 1 (after image).

Field names, formats and examples follow the entity schemas in api/API_SAP_Source.yaml. The sources are
generated independently of each other and of the GL: an AP invoice here has no matching ACDOCA lines.
These are pure functions: the same seed and the same current image always give the same output.
"""
from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Iterable

from sim.common.reference_data import COMPANY_CODES, COST_CENTRES
from sim.mock_sap.generator import fiscal_year_and_period, sap_date

CENT = Decimal("0.01")
MILLI = Decimal("0.001")
NEVER = "99991231"
NOT_SET = "00000000"
FX_RATES = {"INR": Decimal("1"), "USD": Decimal("83.25"), "EUR": Decimal("90.10")}  # INR per unit

Groups = list[list[dict]]


@dataclass
class GenContext:
    """Inputs shared by all generators of one /admin/sources/generate call."""

    rng: random.Random
    today: date
    timestamp: str             # change time, YYYYMMDDHHMMSS (UTC)
    company_codes: list[str]   # only these company codes get new records


@dataclass(frozen=True)
class Partner:
    """Supplier (LFA1/LFC1) or customer (KNA1/KNC1) master record."""

    number: str
    name: str
    city: str
    country: str
    gstin: str          # STCD3, empty for foreign partners
    account_group: str  # KTOKK / KTOKD
    payment_terms: str  # ZTERM
    days: int           # net payment days of ZTERM
    currency: str
    text: str           # typical item text
    tds_rate: Decimal = Decimal("0")  # TDS withheld on the net amount (suppliers of services)


SUPPLIERS = (
    Partner("0000300012", "Shree Ganesh Engineering Works", "Pune", "IN", "27AABCS1234F1Z5", "ZDOM", "Z030",
            30, "INR", "Spindle repair - VMC-850", Decimal("0.02")),
    Partner("0000300045", "Jamshedpur Steel Traders", "Jamshedpur", "IN", "20AACCJ4567H1Z9", "ZDOM", "Z045",
            45, "INR", "HR steel sheet 2mm supply"),
    Partner("0000300078", "Kaveri Bearings Pvt Ltd", "Hosur", "IN", "33AAGCK7890M1Z3", "ZDOM", "Z030",
            30, "INR", "Ball bearings 6205 supply"),
    Partner("0000300091", "Sabarmati Power Services", "Ahmedabad", "IN", "24AAFCS2345P1Z7", "ZDOM", "Z015",
            15, "INR", "Substation O&M service", Decimal("0.02")),
    Partner("0000300099", "Rhein Werkzeug GmbH", "Stuttgart", "DE", "", "ZIMP", "Z060",
            60, "EUR", "Imported hobbing tools"),
)
CUSTOMERS = (
    Partner("0000100045", "Deccan Auto Components Pvt Ltd", "Bengaluru", "IN", "29AAFCD5678K1Z2", "ZDOM", "Z045",
            45, "INR", "Gearbox A200"),
    Partner("0000100052", "Pune Tractor Works Ltd", "Pune", "IN", "27AABCP3456L1Z8", "ZDOM", "Z030",
            30, "INR", "Gearbox B350"),
    Partner("0000100067", "Narmada Motors Ltd", "Vadodara", "IN", "24AACCN6789Q1Z4", "ZDOM", "Z060",
            60, "INR", "Drive shaft S40"),
    Partner("0000100081", "Coromandel Engineering Co", "Chennai", "IN", "33AADCC1234R1Z6", "ZDOM", "Z030",
            30, "INR", "Gearbox A200"),
    Partner("0000100090", "Great Lakes Drivetrain Inc", "Detroit", "US", "", "ZEXP", "Z060",
            60, "USD", "Gearbox B350 export"),
)


@dataclass(frozen=True)
class Material:
    number: str
    text: str
    unit: str
    price_control: str  # S = standard price, V = moving average
    price: Decimal      # INR per unit
    kind: str           # RM raw material, CP component, FG finished good


MATERIALS = (
    Material("RM-STEEL-HR-2MM", "HR steel sheet 2mm IS 2062 E250", "KG", "S", Decimal("64.50"), "RM"),
    Material("RM-ALU-BAR-50", "Aluminium round bar 50mm", "KG", "V", Decimal("245.00"), "RM"),
    Material("CP-BEARING-6205", "Ball bearing 6205-2RS", "EA", "S", Decimal("185.00"), "CP"),
    Material("FG-GBX-A200", "Gearbox assembly A200", "EA", "S", Decimal("7800.00"), "FG"),
    Material("FG-GBX-B350", "Gearbox assembly B350", "EA", "S", Decimal("12500.00"), "FG"),
    Material("FG-SHAFT-S40", "Drive shaft S40", "EA", "S", Decimal("2100.00"), "FG"),
)
PURCHASED = tuple(material for material in MATERIALS if material.kind != "FG")
FINISHED = tuple(material for material in MATERIALS if material.kind == "FG")

# Cost centre -> (company code, plant, category KOSAR, short text, long text, person responsible, profit centre)
COST_CENTRE_MASTER = {
    "110100": ("MC01", "PL01", "F", "PL01 Machining", "Pune plant - CNC machining shop", "Rahul Patil", "101000"),
    "110200": ("MC01", "PL01", "F", "PL01 Assembly", "Pune plant - gearbox assembly line", "Sneha Kulkarni",
               "101000"),
    "120100": ("MC01", "PL02", "F", "PL02 Press shop", "Chakan plant - sheet metal press shop", "Amit Deshmukh",
               "102000"),
    "130100": ("MC01", "PL03", "V", "PL03 Admin", "Nashik plant - administration", "Meera Kulkarni", "102000"),
    "210100": ("MC02", "PL04", "F", "PL04 Foundry", "Sanand plant - foundry", "Kiran Shah", "201000"),
    "310100": ("MC03", "PL06", "F", "PL06 Machining", "Hosur plant - CNC machining", "Lakshmi Narayanan",
               "301000"),
}
# Profit centre -> (company code, short text, long text, person responsible)
PROFIT_CENTRE_MASTER = {
    "101000": ("MC01", "Pune Gearbox", "Pune plant - automotive gearbox business", "Ananya Iyer"),
    "102000": ("MC01", "Chakan Pressings", "Chakan plant - pressed components business", "Vikram Joshi"),
    "201000": ("MC02", "Sanand Castings", "Sanand plant - castings business", "Mehul Patel"),
    "301000": ("MC03", "Hosur Drivetrain", "Hosur plant - drivetrain business", "Priya Raman"),
}
PEOPLE = ("Rohan Mehta", "Kavya Nair", "Arjun Rao", "Divya Menon", "Suresh Pillai", "Neha Gupta")

# House bank per company code: (HBKID, HKTID, account number)
HOUSE_BANKS = {
    "MC01": ("HDFC1", "CA001", "50200012344521"),
    "MC02": ("ICIC1", "CA001", "002405001234"),
    "MC03": ("SBIN1", "CA001", "38201234567"),
}
OPENING_BALANCE = Decimal("25000000.00")

# Asset class -> useful life in months (straight-line depreciation)
ASSET_LIFE_MONTHS = {"2000": 360, "3000": 120, "4000": 60}
# (company code, main asset number, class, description, capitalisation date, APC, cost centre, plant)
ASSET_REGISTER = (
    ("MC01", "000010000123", "3000", "CNC vertical machining centre VMC-850", date(2023, 7, 15),
     Decimal("8500000.00"), "110100", "PL01"),
    ("MC01", "000010000124", "3000", "Gear hobbing machine GH-400", date(2022, 4, 10),
     Decimal("6200000.00"), "110100", "PL01"),
    ("MC01", "000020000011", "2000", "Press shop building extension", date(2021, 4, 1),
     Decimal("25000000.00"), "120100", "PL02"),
    ("MC01", "000040000031", "4000", "Forklift 3T electric", date(2024, 1, 5),
     Decimal("1450000.00"), "130100", "PL03"),
    ("MC02", "000010000201", "3000", "Induction melting furnace 2T", date(2022, 9, 1),
     Decimal("18000000.00"), "210100", "PL04"),
    ("MC03", "000010000301", "3000", "CNC turning centre TC-300", date(2024, 6, 1),
     Decimal("5400000.00"), "310100", "PL06"),
)
# Assets that new acquisitions are made from: (class, description, typical APC)
NEW_ASSETS = (
    ("3000", "CNC machining centre", Decimal("4200000.00")),
    ("4000", "Electric forklift", Decimal("1500000.00")),
    ("3000", "Coordinate measuring machine", Decimal("3100000.00")),
)

# CO cost elements for budget vs actual: (cost element, source table, monthly plan base in INR)
BUDGET_ELEMENTS = (("0000610200", "COSP", 120000), ("0000620000", "COSP", 300000), ("0000943100", "COSS", 80000))


# Small helpers

def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_EVEN)


def money(value: Decimal) -> str:
    """Amount with two decimals, for example "1500.00"."""
    return f"{cents(value):.2f}"


def quantity(value: Decimal) -> str:
    """Quantity with three decimals, for example "20.000"."""
    return f"{value.quantize(MILLI, rounding=ROUND_HALF_EVEN):.3f}"


def _created(record: dict) -> dict:
    record.update({"ODQ_CHANGEMODE": "C", "ODQ_ENTITYCNTR": 1})
    return record


def _changed(record: dict, **fields) -> dict:
    """New version (after image) of an existing record."""
    updated = dict(record)
    updated.update(fields)
    updated.update({"ODQ_CHANGEMODE": "U", "ODQ_ENTITYCNTR": 1})
    return updated


def plants_of(company_codes: Iterable[str]) -> list[tuple[str, str]]:
    """(company code, plant) pairs of the given company codes."""
    return [(code, plant) for code in company_codes for plant in COMPANY_CODES[code]["plants"]]


def company_of_plant(plant: str) -> str:
    return next(code for code, data in COMPANY_CODES.items() if plant in data["plants"])


def profit_centres_of(company_code: str) -> list[str]:
    return [centre for centre, data in PROFIT_CENTRE_MASTER.items() if data[0] == company_code]


def gst_split(net_inr: Decimal, partner: Partner, company_code: str) -> dict[str, Decimal]:
    """18% GST on a domestic trade: CGST + SGST within one state, IGST between states. None for imports
    and exports (handled by customs or zero-rated)."""
    gst = {component: Decimal("0") for component in ("cgst", "sgst", "igst", "utgst", "cess")}
    if partner.country != "IN":
        return gst
    if partner.gstin[:2] == COMPANY_CODES[company_code]["gst_state"]:
        gst["cgst"] = gst["sgst"] = cents(net_inr * Decimal("0.09"))
    else:
        gst["igst"] = cents(net_inr * Decimal("0.18"))
    return gst


def gst_fields(gst: dict[str, Decimal]) -> dict[str, str]:
    return {f"ZZ_{component.upper()}_HSL": money(gst[component])
            for component in ("cgst", "sgst", "igst", "utgst", "cess")}


def tax_code(partner: Partner, gst: dict[str, Decimal], purchase: bool) -> str:
    if partner.country != "IN":
        return "V0" if purchase else "O0"
    if purchase:
        return "G2" if gst["igst"] else "G1"
    return "O2" if gst["igst"] else "O1"


class NumberRange:
    """Next free document number per scope and block, where a block is one 100-million range such as
    1900000001-1999999999. The last used numbers are read from the current records."""

    def __init__(self, used: Iterable[tuple[tuple, int]] = ()) -> None:
        self._last: dict[tuple, int] = {}
        for scope, number in used:
            self._remember(scope, number)

    def _remember(self, scope: tuple, number: int) -> None:
        key = (scope, number // 100_000_000)
        self._last[key] = max(self._last.get(key, 0), number)

    def take(self, scope: tuple, start: int) -> int:
        key = (scope, start // 100_000_000)
        number = max(self._last.get(key, start - 1) + 1, start)
        self._last[key] = number
        return number


def _initials(name: str) -> str:
    return "".join(word[0] for word in name.split() if word[0].isalpha())[:4].upper()


def _posting_dates(rng: random.Random, today: date) -> tuple[date, date, int]:
    """(posting date, document date, fiscal year) of a new posting in the last few days."""
    posting = today - timedelta(days=rng.randint(0, 3))
    document = posting - timedelta(days=rng.randint(0, 5))
    return posting, document, fiscal_year_and_period(posting)[0]


def _zero_gst() -> dict[str, Decimal]:
    return {component: Decimal("0") for component in ("cgst", "sgst", "igst", "utgst", "cess")}


_GST_FIELDS = ("ZZ_CGST_HSL", "ZZ_SGST_HSL", "ZZ_IGST_HSL", "ZZ_UTGST_HSL", "ZZ_CESS_HSL")


# SRC-002 Accounts Payable and SRC-003 Accounts Receivable

# Field order of the SupplierOpenItem and CustomerOpenItem schemas
SUPPLIER_FIELDS = ("BUKRS", "LIFNR", "GJAHR", "BELNR", "BUZEI", "UMSKS", "UMSKZ", "AUGDT", "AUGBL", "ZUONR",
                   "BLART", "BUDAT", "BLDAT", "ZFBDT", "ZTERM", "NETDT", "SHKZG", "DMBTR", "HWAER", "WRBTR",
                   "WAERS", "QBSHB", "XBLNR", "SGTXT", "PRCTR", "BUPLA", "MWSKZ", "AKONT", "NAME1", "LAND1",
                   "ORT01", "KTOKK", "STCD3", "ZZ_ITEMSTATUS", *_GST_FIELDS)
CUSTOMER_FIELDS = ("BUKRS", "KUNNR", "GJAHR", "BELNR", "BUZEI", "UMSKS", "UMSKZ", "AUGDT", "AUGBL", "ZUONR",
                   "BLART", "BUDAT", "BLDAT", "ZFBDT", "ZTERM", "NETDT", "SHKZG", "DMBTR", "HWAER", "WRBTR",
                   "WAERS", "XBLNR", "SGTXT", "PRCTR", "BUPLA", "MWSKZ", "MANST", "AKONT", "NAME1", "LAND1",
                   "ORT01", "KTOKD", "STCD3", "ZZ_ITEMSTATUS", *_GST_FIELDS)


def _new_invoice(ctx: GenContext, numbers: NumberRange, supplier: bool) -> dict:
    """A new open supplier invoice (KR, credit) or customer invoice (DR, debit) with 18% GST.

    For suppliers of services, 2% TDS is withheld at invoice time, so the supplier line is
    net + GST - TDS and QBSHB shows the TDS (as in the API example: 100,000 + 18,000 - 2,000 = 116,000).
    """
    rng = ctx.rng
    company_code = rng.choice(ctx.company_codes)
    partner = rng.choice(SUPPLIERS if supplier else CUSTOMERS)
    posting, document, fiscal_year = _posting_dates(rng, ctx.today)
    belnr = numbers.take((company_code, fiscal_year), 1900000001 if supplier else 1800000001)
    net = cents(Decimal(rng.randint(10_000_00, 10_00_000_00)) / 100)
    gst = gst_split(net, partner, company_code)
    rate = FX_RATES[partner.currency]
    tds = cents(net * partner.tds_rate)
    if supplier:
        amount = net + sum(gst.values()) - tds
        assignment = f"45{rng.randint(0, 99_999_999):08d}"  # purchase order
        years = f"{fiscal_year % 100:02d}-{(fiscal_year + 1) % 100:02d}"
        reference = f"{_initials(partner.name)}/{years}/{belnr % 10000:04d}"
        text = f"{partner.text} - {rng.choice(COMPANY_CODES[company_code]['plants'])}"
    else:
        amount = net + sum(gst.values())
        assignment = f"{rng.randint(10_000_001, 10_099_999):010d}"  # sales order
        reference = f"{9_000_000_000 + belnr % 100_000_000:010d}"   # billing document
        text = f"{partner.text} x {rng.randint(5, 80)} - SO {assignment.lstrip('0')}"
    values = {
        "BUKRS": company_code, "LIFNR": partner.number, "KUNNR": partner.number,
        "GJAHR": f"{fiscal_year:04d}", "BELNR": f"{belnr:010d}", "BUZEI": "001", "UMSKS": "", "UMSKZ": "",
        "AUGDT": NOT_SET, "AUGBL": "", "ZUONR": assignment, "BLART": "KR" if supplier else "DR",
        "BUDAT": sap_date(posting), "BLDAT": sap_date(document), "ZFBDT": sap_date(document),
        "ZTERM": partner.payment_terms, "NETDT": sap_date(document + timedelta(days=partner.days)),
        "SHKZG": "H" if supplier else "S", "DMBTR": money(amount), "HWAER": "INR",
        "WRBTR": money(amount / rate), "WAERS": partner.currency, "QBSHB": money(tds / rate),
        "XBLNR": reference[:16], "SGTXT": text[:50],
        "PRCTR": rng.choice(profit_centres_of(company_code)).zfill(10),
        "BUPLA": COMPANY_CODES[company_code]["bupla"], "MWSKZ": tax_code(partner, gst, purchase=supplier),
        "MANST": "0", "AKONT": "0000211000" if supplier else "0000140000", "NAME1": partner.name,
        "LAND1": partner.country, "ORT01": partner.city, "KTOKK": partner.account_group,
        "KTOKD": partner.account_group, "STCD3": partner.gstin, "ZZ_ITEMSTATUS": "O", **gst_fields(gst),
    }
    return _created({field: values[field] for field in (SUPPLIER_FIELDS if supplier else CUSTOMER_FIELDS)})


def _clear(ctx: GenContext, invoice: dict, numbers: NumberRange, supplier: bool) -> list[dict]:
    """Pay an open invoice in full. The invoice gets the clearing date and document (an update), and the
    payment is a new item that is cleared at once (SAP F110 for suppliers, F-28 for customers)."""
    fiscal_year, _ = fiscal_year_and_period(ctx.today)
    payment_number = numbers.take((invoice["BUKRS"], fiscal_year), 2000000001 if supplier else 1400000001)
    clearing = {"AUGDT": sap_date(ctx.today), "AUGBL": f"{payment_number:010d}", "ZZ_ITEMSTATUS": "C"}
    payment = {
        **invoice, **clearing, **gst_fields(_zero_gst()),
        "GJAHR": f"{fiscal_year:04d}", "BELNR": f"{payment_number:010d}", "BUZEI": "001",
        "BLART": "KZ" if supplier else "DZ", "BUDAT": sap_date(ctx.today), "BLDAT": sap_date(ctx.today),
        "ZFBDT": sap_date(ctx.today), "NETDT": sap_date(ctx.today), "SHKZG": "S" if supplier else "H",
        "SGTXT": "Payment run F110" if supplier else f"Incoming payment {invoice['XBLNR']}", "MWSKZ": "",
    }
    if supplier:
        payment["QBSHB"] = "0.00"
    return [_changed(invoice, **clearing), _created(payment)]


def _items(ctx: GenContext, current: list[dict], count: int, supplier: bool) -> Groups:
    numbers = NumberRange(((item["BUKRS"], int(item["GJAHR"])), int(item["BELNR"])) for item in current)
    invoice_type = "KR" if supplier else "DR"
    open_invoices = sorted(
        (item for item in current if item["ZZ_ITEMSTATUS"] == "O" and item["BLART"] == invoice_type
         and item["BUKRS"] in ctx.company_codes),
        key=lambda item: (item["BUKRS"], item["GJAHR"], item["BELNR"]))
    groups: Groups = []
    for _ in range(count):
        if open_invoices and ctx.rng.random() < 0.3:
            invoice = open_invoices.pop(ctx.rng.randrange(len(open_invoices)))
            groups.append(_clear(ctx, invoice, numbers, supplier))
        else:
            invoice = _new_invoice(ctx, numbers, supplier)
            open_invoices.append(invoice)
            groups.append([invoice])
    return groups


def supplier_items(ctx: GenContext, current: list[dict], count: int) -> Groups:
    """SRC-002: `count` events, about 70% new supplier invoices (KR) and 30% payments that clear one."""
    return _items(ctx, current, count, supplier=True)


def customer_items(ctx: GenContext, current: list[dict], count: int) -> Groups:
    """SRC-003: `count` events, about 70% new customer invoices (DR) and 30% incoming payments."""
    return _items(ctx, current, count, supplier=False)


# SRC-004 Cost Centres and SRC-005 Profit Centres (master data)

def _cost_centre(number: str, company_code: str, plant: str, category: str, short_text: str, long_text: str,
                 person: str, profit_centre: str, valid_from: date) -> dict:
    area = f"{plant}_{'PROD' if category == 'F' else 'ADMIN'}"
    path = f"MCCA/MCCA_{company_code}/MCCA_{plant}/{area}"
    return {
        "KOKRS": "MCCA", "KOSTL": number.zfill(10), "DATBI": NEVER, "DATAB": sap_date(valid_from),
        "BUKRS": company_code, "KOSAR": category, "VERAK": person, "KHINR": area,
        "PRCTR": profit_centre.zfill(10), "WAERS": "INR", "SPRAS": "E", "KTEXT": short_text[:20],
        "LTEXT": long_text[:40], "ZZ_HIER_PATH": path, "ZZ_HIER_LEVEL": path.count("/") + 2,
    }


def _profit_centre(number: str, company_code: str, short_text: str, long_text: str, person: str,
                   valid_from: date) -> dict:
    path = f"MCCA/MCCA_{company_code}"
    return {
        "KOKRS": "MCCA", "PRCTR": number.zfill(10), "DATBI": NEVER, "DATAB": sap_date(valid_from),
        "BUKRS": company_code, "SEGMENT": "MFG_AUTO", "KHINR": f"MCCA_{company_code}", "VERAK": person,
        "SPRAS": "E", "KTEXT": short_text[:20], "LTEXT": long_text[:40], "MCTXT": short_text.upper()[:20],
        "ZZ_HIER_PATH": path, "ZZ_HIER_LEVEL": path.count("/") + 2,
    }


def _master_data(ctx: GenContext, current: list[dict], count: int, master: list[dict], key_field: str,
                 new_record) -> Groups:
    """Load the fixed master records that are missing (one group), then make `count` changes:
    about 70% a new person responsible on an existing record, 30% a new record from `new_record`."""
    known = {record[key_field] for record in current}
    initial = [_created(record) for record in master
               if record[key_field] not in known and record["BUKRS"] in ctx.company_codes]
    groups: Groups = [initial] if initial else []
    records = {record[key_field]: record for record in [*current, *initial]
               if record["BUKRS"] in ctx.company_codes}
    for _ in range(count):
        if not records:
            break
        if ctx.rng.random() < 0.3:
            record = _created(new_record(ctx, records))
        else:
            existing = records[ctx.rng.choice(sorted(records))]
            person = ctx.rng.choice([name for name in PEOPLE if name != existing["VERAK"]])
            record = _changed(existing, VERAK=person)
        records[record[key_field]] = record
        groups.append([record])
    return groups


def cost_centres(ctx: GenContext, current: list[dict], count: int) -> Groups:
    """SRC-004: the cost centres of reference_data, then `count` changes (new person or new cost centre)."""
    master = [_cost_centre(number, *data, valid_from=COST_CENTRES[number][0])
              for number, data in COST_CENTRE_MASTER.items()]

    def new_cost_centre(ctx: GenContext, records: dict[str, dict]) -> dict:
        template = records[ctx.rng.choice(sorted(records))]
        prefix = template["KOSTL"][:6]  # same plant block, for example 000011xxxx
        number = max(int(key) for key in records if key.startswith(prefix)) + 100
        plant = template["KHINR"].split("_")[0]
        return _cost_centre(str(number), template["BUKRS"], plant, template["KOSAR"],
                            f"{plant} Cell {number % 1000:03d}", f"{plant} - new production cell {number}",
                            ctx.rng.choice(PEOPLE), template["PRCTR"], ctx.today)

    return _master_data(ctx, current, count, master, "KOSTL", new_cost_centre)


def profit_centres(ctx: GenContext, current: list[dict], count: int) -> Groups:
    """SRC-005: the profit centres of reference_data, then `count` changes (new person or new profit centre)."""
    master = [_profit_centre(number, *data, valid_from=date(2020, 4, 1))
              for number, data in PROFIT_CENTRE_MASTER.items()]

    def new_profit_centre(ctx: GenContext, records: dict[str, dict]) -> dict:
        company_code = ctx.rng.choice(sorted({record["BUKRS"] for record in records.values()}))
        number = max(int(key) for key, record in records.items() if record["BUKRS"] == company_code) + 1000
        return _profit_centre(str(number), company_code, f"{company_code} Business {number % 100000 // 1000}",
                              f"{company_code} - new business line {number}", ctx.rng.choice(PEOPLE), ctx.today)

    return _master_data(ctx, current, count, master, "PRCTR", new_profit_centre)


# SRC-006 Material Ledger and SRC-012 Inventory

_ALL_PLANTS = [plant for data in COMPANY_CODES.values() for plant in data["plants"]]
# Cost estimate number (KALNR) of every material in every plant
COST_ESTIMATES = {(material.number, plant): f"{100_004_000 + index + 1:012d}"
                  for index, (material, plant) in enumerate(
                      (material, plant) for material in MATERIALS for plant in _ALL_PLANTS)}


def _random_stock(rng: random.Random, material: Material) -> Decimal:
    if material.unit == "KG":
        return Decimal(rng.randint(5_000, 60_000))
    return Decimal(rng.randint(500, 5_000) if material.kind == "CP" else rng.randint(50, 800))


def _stock_movement(rng: random.Random, material: Material, stock: Decimal) -> Decimal:
    """New stock after a goods receipt or goods issue (never below zero)."""
    step = _random_stock(rng, material) / 5
    return max(stock + (step if rng.random() < 0.5 else -step), Decimal("0"))


def _valuation(rng: random.Random, material: Material, company_code: str, plant: str, fiscal_year: int,
               period: int, stock: Decimal) -> dict:
    actual_price = cents(material.price * (1 + Decimal(rng.randint(-300, 300)) / 10000))  # +-3% variance
    standard = material.price_control == "S"
    value_price = material.price if standard else actual_price
    return {
        "KALNR": COST_ESTIMATES[(material.number, plant)], "MATNR": material.number, "BWKEY": plant,
        "BWTAR": "", "BUKRS": company_code, "BDATJ": f"{fiscal_year:04d}", "POPER": f"{period:03d}",
        "CURTP": "10", "WAERS": "INR", "VPRSV": material.price_control,
        "STPRS": money(material.price if standard else Decimal("0")), "PVPRS": money(actual_price),
        "PEINH": "1", "LBKUM": quantity(stock), "MEINS": material.unit, "SALK3": money(stock * value_price),
    }


def material_ledger(ctx: GenContext, current: list[dict], count: int) -> Groups:
    """SRC-006: one valuation row per material and plant for the current period (one group when missing),
    then `count` stock changes that update quantity, actual price and value."""
    fiscal_year, period = fiscal_year_and_period(ctx.today)
    year, poper = f"{fiscal_year:04d}", f"{period:03d}"
    rows = {(row["MATNR"], row["BWKEY"]): row for row in current if row["BDATJ"] == year and row["POPER"] == poper}
    combinations = [(material, company_code, plant) for company_code, plant in plants_of(ctx.company_codes)
                    for material in MATERIALS]
    initial = [_created(_valuation(ctx.rng, material, company_code, plant, fiscal_year, period,
                                   _random_stock(ctx.rng, material)))
               for material, company_code, plant in combinations if (material.number, plant) not in rows]
    groups: Groups = [initial] if initial else []
    rows.update({(row["MATNR"], row["BWKEY"]): row for row in initial})
    for _ in range(count):
        material, company_code, plant = ctx.rng.choice(combinations)
        old = rows[(material.number, plant)]
        stock = _stock_movement(ctx.rng, material, Decimal(old["LBKUM"]))
        new = _changed(old, **_valuation(ctx.rng, material, company_code, plant, fiscal_year, period, stock))
        rows[(material.number, plant)] = new
        groups.append([new])
    return groups


def _stock(material: Material, company_code: str, plant: str, unrestricted: Decimal, inspection: Decimal,
           blocked: Decimal, timestamp: str) -> dict:
    standard = material.price_control == "S"
    return {
        "MATNR": material.number, "WERKS": plant, "LGORT": "FG01" if material.kind == "FG" else "RM01",
        "BUKRS": company_code, "LABST": quantity(unrestricted), "INSME": quantity(inspection),
        "SPEME": quantity(blocked), "RETME": "0.000", "UMLME": "0.000", "MEINS": material.unit, "BWKEY": plant,
        "VPRSV": material.price_control, "STPRS": money(material.price if standard else Decimal("0")),
        "VERPR": money(Decimal("0") if standard else material.price), "PEINH": "1", "WAERS": "INR",
        "ZZ_SNAPSHOT_TS": timestamp,
    }


def material_stock(ctx: GenContext, current: list[dict], count: int) -> Groups:
    """SRC-012: stock of every material in every plant (one group when missing), then `count` goods
    movements: receipts, issues and releases from quality inspection."""
    rows = {(row["MATNR"], row["WERKS"]): row for row in current}
    combinations = [(material, company_code, plant) for company_code, plant in plants_of(ctx.company_codes)
                    for material in MATERIALS]
    initial = []
    for material, company_code, plant in combinations:
        if (material.number, plant) not in rows:
            stock = _random_stock(ctx.rng, material)
            initial.append(_created(_stock(material, company_code, plant, stock, cents(stock / 40),
                                           cents(stock / 100), ctx.timestamp)))
    groups: Groups = [initial] if initial else []
    rows.update({(row["MATNR"], row["WERKS"]): row for row in initial})
    for _ in range(count):
        material, company_code, plant = ctx.rng.choice(combinations)
        old = rows[(material.number, plant)]
        unrestricted, inspection = Decimal(old["LABST"]), Decimal(old["INSME"])
        if ctx.rng.random() < 0.2:  # quality inspection releases its stock
            unrestricted, inspection = unrestricted + inspection, Decimal("0")
        else:
            unrestricted = _stock_movement(ctx.rng, material, unrestricted)
        new = _changed(old, **_stock(material, company_code, plant, unrestricted, inspection,
                                     Decimal(old["SPEME"]), ctx.timestamp))
        rows[(material.number, plant)] = new
        groups.append([new])
    return groups


# SRC-007 Purchase Orders and SRC-008 Sales Orders

def _new_purchase_order(ctx: GenContext, numbers: NumberRange) -> list[dict]:
    rng = ctx.rng
    company_code = rng.choice(ctx.company_codes)
    plant = rng.choice(COMPANY_CODES[company_code]["plants"])
    supplier = rng.choice(SUPPLIERS)
    rate = FX_RATES[supplier.currency]
    order_number = numbers.take((), 4500000001)
    purchasing_group = rng.choice(("P01", "P02", "P03"))
    delivery = ctx.today + timedelta(days=rng.randint(7, 30))
    items = []
    for index in range(rng.randint(1, 3)):
        material = rng.choice(PURCHASED)
        ordered = Decimal(rng.randint(1_000, 20_000) if material.unit == "KG" else rng.randint(100, 2_000))
        price = cents(material.price * (1 + Decimal(rng.randint(-50, 50)) / 1000) / rate)
        net = cents(ordered * price)
        gst = gst_split(cents(net * rate), supplier, company_code)
        items.append(_created({
            "EBELN": f"{order_number:010d}", "EBELP": f"{(index + 1) * 10:05d}", "BUKRS": company_code,
            "BSTYP": "F", "BSART": "NB", "LIFNR": supplier.number, "EKORG": f"MP{company_code[-2:]}",
            "EKGRP": purchasing_group, "AEDAT": sap_date(ctx.today), "ERNAM": "PURCH01",
            "MATNR": material.number, "TXZ01": material.text[:40], "WERKS": plant, "MENGE": quantity(ordered),
            "MEINS": material.unit, "NETPR": money(price), "PEINH": "1", "NETWR": money(net),
            "WAERS": supplier.currency, "MWSKZ": tax_code(supplier, gst, purchase=True),
            "EINDT": sap_date(delivery), "WEMNG": "0.000", "LOEKZ": "", "ELIKZ": "", **gst_fields(gst),
        }))
    return items


def purchase_orders(ctx: GenContext, current: list[dict], count: int) -> Groups:
    """SRC-007: `count` events, about 60% new purchase orders (1-3 items) and 40% changes to an open item:
    a goods receipt (partial or full, full sets ELIKZ) or, now and then, a deletion flag."""
    numbers = NumberRange(((), int(item["EBELN"])) for item in current)
    open_items = sorted((item for item in current if not item["ELIKZ"] and not item["LOEKZ"]
                         and item["BUKRS"] in ctx.company_codes), key=lambda item: (item["EBELN"], item["EBELP"]))
    groups: Groups = []
    for _ in range(count):
        if open_items and ctx.rng.random() < 0.4:
            item = open_items.pop(ctx.rng.randrange(len(open_items)))
            if ctx.rng.random() < 0.1:
                groups.append([_changed(item, LOEKZ="L")])
                continue
            ordered, received = Decimal(item["MENGE"]), Decimal(item["WEMNG"])
            full = ctx.rng.random() < 0.6
            if full:
                received = ordered
            else:
                received += (ordered - received) * Decimal(ctx.rng.randint(20, 70)) / 100
            changed = _changed(item, WEMNG=quantity(received), ELIKZ="X" if full else "")
            if not full:
                open_items.append(changed)
            groups.append([changed])
        else:
            items = _new_purchase_order(ctx, numbers)
            open_items.extend(items)
            groups.append(items)
    return groups


def _new_sales_order(ctx: GenContext, numbers: NumberRange) -> list[dict]:
    rng = ctx.rng
    company_code = rng.choice(ctx.company_codes)
    plant = rng.choice(COMPANY_CODES[company_code]["plants"])
    customer = rng.choice(CUSTOMERS)
    export = customer.country != "IN"
    rate = FX_RATES[customer.currency]
    order_number = numbers.take((), 10000001)
    created_at = f"{rng.randint(9, 18):02d}{rng.randint(0, 59):02d}{rng.randint(0, 59):02d}"
    clerk = rng.choice(("SALES01", "SALES02", "SALES03"))
    delivery = ctx.today + timedelta(days=rng.randint(10, 40))
    items = []
    for index in range(rng.randint(1, 3)):
        material = rng.choice(FINISHED)
        ordered = Decimal(rng.randint(5, 120))
        confirmed = ordered if rng.random() < 0.8 else cents(ordered * Decimal("0.8")).to_integral_value()
        net_inr = cents(ordered * material.price * (1 + Decimal(rng.randint(150, 300)) / 1000))  # 15-30% margin
        gst = gst_split(net_inr, customer, company_code)
        items.append(_created({
            "VBELN": f"{order_number:010d}", "POSNR": f"{(index + 1) * 10:06d}", "ERDAT": sap_date(ctx.today),
            "ERZET": created_at, "ERNAM": clerk, "AUART": "ZEX" if export else "ZOR",
            "VKORG": f"MS{company_code[-2:]}", "VTWEG": "20" if export else "10", "SPART": "00",
            "KUNNR": customer.number, "BUKRS_VF": company_code, "MATNR": material.number,
            "ARKTX": material.text[:40], "WERKS": plant, "KWMENG": quantity(ordered), "VRKME": "EA",
            "NETWR": money(net_inr / rate), "WAERK": customer.currency, "MWSBP": money(sum(gst.values()) / rate),
            "EDATU": sap_date(delivery), "BMENG": quantity(confirmed), "ABGRU": "", "GBSTA": "A",
            **gst_fields(gst),
        }))
    return items


def sales_orders(ctx: GenContext, current: list[dict], count: int) -> Groups:
    """SRC-008: `count` events, about 60% new sales orders (1-3 items) and 40% status changes of an open
    item: partly delivered (GBSTA B), fully delivered (C) or, now and then, rejected (ABGRU 02)."""
    numbers = NumberRange(((), int(item["VBELN"])) for item in current)
    open_items = sorted((item for item in current if item["GBSTA"] != "C" and item["BUKRS_VF"] in ctx.company_codes),
                        key=lambda item: (item["VBELN"], item["POSNR"]))
    groups: Groups = []
    for _ in range(count):
        if open_items and ctx.rng.random() < 0.4:
            item = open_items.pop(ctx.rng.randrange(len(open_items)))
            roll = ctx.rng.random()
            if roll < 0.1:
                changed = _changed(item, ABGRU="02", GBSTA="C")
            elif roll < 0.5 and item["GBSTA"] == "A":
                changed = _changed(item, GBSTA="B")
                open_items.append(changed)
            else:
                changed = _changed(item, GBSTA="C")
            groups.append([changed])
        else:
            items = _new_sales_order(ctx, numbers)
            open_items.extend(items)
            groups.append(items)
    return groups


# SRC-009 Fixed Assets

def _month_index(day: date) -> int:
    return day.year * 12 + day.month - 1


def _accumulated(asset: dict, through_month: int) -> Decimal:
    """Straight-line depreciation from the capitalisation month up to and including `through_month`."""
    months = min(max(through_month - _month_index(asset["capitalised"]) + 1, 0), asset["life"])
    return cents(asset["apc"] * months / asset["life"])


def _asset_value(asset: dict, fiscal_year: int, period: int) -> dict:
    """Values of one asset for one period. KNAFA is the depreciation before the fiscal year, NAFAZ the
    depreciation of this period, ZZ_NBV the net book value at the end of the period."""
    first_month = fiscal_year * 12 + 3  # April of the fiscal year
    before_year = _accumulated(asset, first_month - 1)
    before_period = _accumulated(asset, first_month + period - 2)
    to_period_end = _accumulated(asset, first_month + period - 1)
    return {
        "BUKRS": asset["company_code"], "ANLN1": asset["number"], "ANLN2": "0000", "ANLKL": asset["asset_class"],
        "TXT50": asset["text"][:50], "AKTIV": sap_date(asset["capitalised"]), "DEAKT": NOT_SET,
        "ZUGDT": sap_date(asset["capitalised"]), "KOSTL": asset["cost_centre"].zfill(10),
        "PRCTR": COST_CENTRE_MASTER[asset["cost_centre"]][6].zfill(10), "WERKS": asset["plant"], "AFABE": "01",
        "GJAHR": f"{fiscal_year:04d}", "PERAF": f"{period:03d}", "WAERS": "INR", "KANSW": money(asset["apc"]),
        "KNAFA": money(Decimal("0") - before_year), "NAFAZ": money(Decimal("0") - (to_period_end - before_period)),
        "ZZ_NBV": money(asset["apc"] - to_period_end),
    }


def _asset(company_code: str, number: str, asset_class: str, text: str, capitalised: date, apc: Decimal,
           cost_centre: str, plant: str) -> dict:
    return {"company_code": company_code, "number": number, "asset_class": asset_class, "text": text,
            "capitalised": capitalised, "apc": apc, "cost_centre": cost_centre, "plant": plant,
            "life": ASSET_LIFE_MONTHS[asset_class]}


def _asset_from_record(record: dict) -> dict:
    day = record["AKTIV"]
    return _asset(record["BUKRS"], record["ANLN1"], record["ANLKL"], record["TXT50"],
                  date(int(day[:4]), int(day[4:6]), int(day[6:])), Decimal(record["KANSW"]),
                  record["KOSTL"].lstrip("0"), record["WERKS"])


def fixed_assets(ctx: GenContext, current: list[dict], count: int) -> Groups:
    """SRC-009: a depreciation run for every period of the current fiscal year that an asset has no values
    for yet (one group per asset), then `count` new acquisitions capitalised today."""
    fiscal_year, period = fiscal_year_and_period(ctx.today)
    assets = {(entry[0], entry[1]): _asset(*entry) for entry in ASSET_REGISTER if entry[0] in ctx.company_codes}
    for record in current:
        if record["BUKRS"] in ctx.company_codes:
            assets.setdefault((record["BUKRS"], record["ANLN1"]), _asset_from_record(record))
    posted = {(record["BUKRS"], record["ANLN1"], record["GJAHR"], record["PERAF"]) for record in current}
    first_month = fiscal_year * 12 + 3
    groups: Groups = []
    for key in sorted(assets):
        asset = assets[key]
        rows = [_created(_asset_value(asset, fiscal_year, p)) for p in range(1, period + 1)
                if first_month + p - 1 >= _month_index(asset["capitalised"])
                and (*key, f"{fiscal_year:04d}", f"{p:03d}") not in posted]
        if rows:
            groups.append(rows)
    numbers = NumberRange(((code,), int(number)) for code, number in assets)
    for _ in range(count):
        company_code = ctx.rng.choice(ctx.company_codes)
        asset_class, text, base_value = ctx.rng.choice(NEW_ASSETS)
        cost_centre = ctx.rng.choice(sorted(number for number, data in COST_CENTRE_MASTER.items()
                                            if data[0] == company_code))
        number = numbers.take((company_code,), 90000001)  # new acquisitions range
        apc = cents(base_value * (1 + Decimal(ctx.rng.randint(-100, 100)) / 1000))
        asset = _asset(company_code, f"{number:012d}", asset_class, text, ctx.today, apc, cost_centre,
                       COST_CENTRE_MASTER[cost_centre][1])
        groups.append([_created(_asset_value(asset, fiscal_year, period))])
    return groups


# SRC-010 Bank Statements

BANK_NAMES = {"HDFC1": "HDFC BANK LTD", "ICIC1": "ICICI BANK LTD", "SBIN1": "STATE BANK OF INDIA"}


def bank_statements(ctx: GenContext, current: list[dict], count: int) -> Groups:
    """SRC-010: `count` daily statements (3-8 lines each) of the house bank account of a company code.
    The opening balance is the closing balance of the previous statement of that account, and
    closing = opening + credits (H, money in) - debits (S, money out). About 10% of the lines are not
    posted to the GL yet (VB1OK and BELNR empty)."""
    rng = ctx.rng
    numbers = NumberRange(((line["BUKRS"], int(line["GJAHR"])), int(line["BELNR"]))
                          for line in current if line["BELNR"])
    last_key = max((int(line["KUKEY"]) for line in current), default=0)
    last_statement: dict[str, tuple[int, Decimal]] = {}
    for line in current:
        number = int(line["AZNUM"])
        if number > last_statement.get(line["BUKRS"], (0, Decimal("0")))[0]:
            last_statement[line["BUKRS"]] = (number, Decimal(line["ESBTR"]))
    fiscal_year, _ = fiscal_year_and_period(ctx.today)
    domestic_customers = [partner for partner in CUSTOMERS if partner.country == "IN"]
    domestic_suppliers = [partner for partner in SUPPLIERS if partner.country == "IN"]
    groups: Groups = []
    for _ in range(count):
        company_code = rng.choice(ctx.company_codes)
        bank, account_id, account_number = HOUSE_BANKS[company_code]
        statement_number, opening = last_statement.get(company_code, (0, OPENING_BALANCE))
        statement_number += 1
        last_key += 1
        lines = []
        for line_number in range(1, rng.randint(3, 8) + 1):
            # (counterparty, H = money in / S = money out, external code, posting rule, amount)
            roll = rng.random()
            if roll < 0.45:
                partner, direction, rule = rng.choice(domestic_customers).name, "H", "Z005"
                code, amount = rng.choice(("NEFT", "RTGS")), Decimal(rng.randint(50_000_00, 15_00_000_00)) / 100
            elif roll < 0.9:
                partner, direction, rule = rng.choice(domestic_suppliers).name, "S", "Z001"
                code, amount = rng.choice(("NEFT", "RTGS")), Decimal(rng.randint(20_000_00, 8_00_000_00)) / 100
            else:
                partner, direction, rule = BANK_NAMES[bank], "S", "Z010"
                code, amount = "CHG", Decimal(rng.randint(100_00, 5_000_00)) / 100
            posted = rng.random() < 0.9
            document = numbers.take((company_code, fiscal_year), 1500000001) if posted else None
            lines.append({
                "KUKEY": f"{last_key:08d}", "ESNUM": f"{line_number:05d}", "BUKRS": company_code, "HBKID": bank,
                "HKTID": account_id, "KTONR": account_number, "AZNUM": f"{statement_number:05d}",
                "AZDAT": sap_date(ctx.today), "WAERS": "INR", "SSBTR": "", "ESBTR": "",
                "VALUT": sap_date(ctx.today), "BUDAT": sap_date(ctx.today), "KWBTR": money(amount),
                "EPVOZ": direction, "VGEXT": code, "VGINT": rule, "VB1OK": "X" if posted else "",
                "BELNR": f"{document:010d}" if document else "", "GJAHR": f"{fiscal_year:04d}" if posted else "",
                "ZZ_BANK_REFERENCE": f"{bank[:4]}N{sap_date(ctx.today)}{rng.randint(10**7, 10**8 - 1)}",
                "ZZ_PARTNER_NAME": partner.upper()[:60],
            })
        closing = opening + sum((Decimal(line["KWBTR"]) if line["EPVOZ"] == "H" else -Decimal(line["KWBTR"]))
                                for line in lines)
        for line in lines:
            line["SSBTR"], line["ESBTR"] = money(opening), money(closing)
        last_statement[company_code] = (statement_number, closing)
        groups.append([_created(line) for line in lines])
    return groups


# SRC-011 Budget vs Actual (full extraction, no ODQ fields)

def _budget_row(cost_centre: str, company_code: str, cost_element: str, source_table: str, fiscal_year: int,
                period: int, value_type: str, amount: Decimal) -> dict:
    number = cost_centre.zfill(10)
    return {
        "KOKRS": "MCCA", "LEDNR": "00", "OBJNR": f"KSMCCA{number}", "BUKRS": company_code, "KOSTL": number,
        "GJAHR": f"{fiscal_year:04d}", "PERIO": f"{period:03d}", "WRTTP": value_type, "VERSN": "000",
        "KSTAR": cost_element, "WKG": money(amount), "ZZ_KWAER": "INR", "ZZ_SOURCE": source_table,
    }


def budget_actual(ctx: GenContext, current: list[dict], count: int) -> Groups:
    """SRC-011: plan (WRTTP 01) for periods 1-12 and actual (WRTTP 04) up to the current period of the
    current fiscal year, per cost centre and cost element, added where missing (one group). Then `count`
    actual postings that raise the current period's actual value of a random cost centre and element."""
    rng = ctx.rng
    fiscal_year, period = fiscal_year_and_period(ctx.today)
    year = f"{fiscal_year:04d}"

    def key(row: dict) -> tuple:
        return row["KOSTL"], row["KSTAR"], row["GJAHR"], row["PERIO"], row["WRTTP"]

    rows = {key(row): row for row in current}
    centres = [(number, data[0]) for number, data in sorted(COST_CENTRE_MASTER.items())
               if data[0] in ctx.company_codes]
    initial = []
    for number, company_code in centres:
        for element, source_table, monthly in BUDGET_ELEMENTS:
            def row(p: int, value_type: str, amount: Decimal) -> dict:
                return _budget_row(number, company_code, element, source_table, fiscal_year, p, value_type, amount)

            for p in range(1, 13):
                plan = Decimal(monthly) * (1 + Decimal(rng.randint(-100, 100)) / 1000)
                if (number.zfill(10), element, year, f"{p:03d}", "01") not in rows:
                    initial.append(row(p, "01", plan))
                if p <= period and (number.zfill(10), element, year, f"{p:03d}", "04") not in rows:
                    share = rng.randint(850, 1150) if p < period else rng.randint(200, 600)  # month still open
                    initial.append(row(p, "04", plan * share / 1000))
    groups: Groups = [initial] if initial else []
    rows.update({key(row): row for row in initial})
    for _ in range(count if centres else 0):
        number, company_code = rng.choice(centres)
        element, source_table, _monthly = rng.choice(BUDGET_ELEMENTS)
        row = rows[(number.zfill(10), element, year, f"{period:03d}", "04")]
        updated = {**row, "WKG": money(Decimal(row["WKG"]) + Decimal(rng.randint(5_000_00, 80_000_00)) / 100)}
        rows[key(updated)] = updated
        groups.append([updated])
    return groups


