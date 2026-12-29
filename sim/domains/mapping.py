"""SAP -> FinSight mappings and data quality checks for SRC-002..SRC-012 -> DST-002..DST-012.

The rules follow mappings/MAP_All_Domains_v1.md (MAP-AP-*, MAP-AR-*, ...). Each domain has:
- `build_<domain>(records, ctx)`: one `Built` per FinSight record, from the SAP records of one unit
  (a unit is what travels as one queue message, for example one bank statement or one purchase order);
- `check_<domain>(records, ctx)`: data quality findings; BLOCK sends the unit to the business exception
  queue, DLQ to the dead letter queue, WARN only logs.
`Built.source` holds control values computed from the SAP fields; the reconciler compares them with what
FinSight stored. Where the mock SAP source has no field for a target attribute, the simplification is
noted at the mapping (for example no MSME flag, no credit limit, no GR/IR history).
These are pure functions. They raise TransformationError (ERR-MAP-*) when a record cannot be mapped.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Optional

from sim.common.reference_data import ASSET_CLASS_LIFE_MONTHS, COMPANY_CODES, COST_CENTRES, FX_RATES_TO_INR, tenant_for
from sim.common.transforms import (
    TransformationError, alpha_out, fiscal_period_to_calendar, is_valid_gstin, line_key, sap_date_to_iso,
)
from sim.transformer.dq import Finding

CENT = Decimal("0.01")
MILLI = Decimal("0.001")
MICRO = Decimal("0.000001")
PLANTS = {plant for data in COMPANY_CODES.values() for plant in data["plants"]}
GST_COMPONENTS = ("cgst", "sgst", "igst", "utgst", "cess")


@dataclass(frozen=True)
class Context:
    environment: str  # DEV / QAS / PRD, decides the tenant suffix
    as_of: date       # extraction date in IST: asOfDate for ageing, snapshotDate for stock


@dataclass
class Built:
    """One FinSight record built from SAP data, before lineage and the record envelope are added."""

    business_key: str
    company_code: str
    entity: dict        # the FinSight entity without tenantId, companyCode and lineage
    lineage: dict       # sapDocumentNumber, fiscalYear, lineItem, sourceObject
    source: dict[str, Decimal] = field(default_factory=dict)  # control values from SAP for reconciliation


# Helpers

def number(value, field_name: str = "amount") -> Decimal:
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise TransformationError("ERR-MAP-001", f"{field_name} is not a number: {value!r}") from exc


def cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_EVEN)


def required_date(value: str, field_name: str) -> str:
    iso = sap_date_to_iso(value)
    if iso is None:
        raise TransformationError("ERR-MAP-001", f"{field_name} is required")
    return iso


def tenant(company_code: str, ctx: Context) -> str:
    tenant_id = tenant_for(company_code, ctx.environment)
    if tenant_id is None:
        raise TransformationError("ERR-MAP-008", f"no FinSight tenant for company code {company_code!r}")
    return tenant_id


def fiscal_year_of(day: date) -> int:
    """Fiscal year (April to March) that a calendar date belongs to."""
    return day.year if day.month >= 4 else day.year - 1


def fiscal_label(year: str | int) -> str:
    year = int(year)
    return f"FY{year}-{(year + 1) % 100:02d}"


def ageing_bucket(days_past_due: int) -> str:
    """Lookup L-02: ageing bucket from days past the net due date."""
    if days_past_due < 0:
        return "NOT_DUE"
    for limit, bucket in ((30, "D0_30"), (60, "D31_60"), (90, "D61_90"), (180, "D91_180")):
        if days_past_due <= limit:
            return bucket
    return "D180_PLUS"


def fx_rate(currency: str) -> Decimal:
    if currency not in FX_RATES_TO_INR:
        raise TransformationError("ERR-MAP-005", f"no exchange rate for {currency!r}")
    return Decimal(FX_RATES_TO_INR[currency])


def hierarchy(path: str) -> dict:
    """Flatten a hierarchy path into level1..level7 (MAP-CC-009): the last node fills the deeper levels.
    An empty path makes an orphan under MCCA/UNASSIGNED."""
    nodes = [node for node in (path or "").split("/") if node]
    orphan = not nodes
    if orphan:
        nodes = ["MCCA", "UNASSIGNED"]
    levels = [node[:24] for node in nodes[:7]]
    levels += [levels[-1]] * (7 - len(levels))
    joined = "/".join(nodes)
    return {**{f"level{i + 1}": level for i, level in enumerate(levels)}, "path": joined[:400],
            "depth": len(nodes), "isOrphan": orphan, "version": hashlib.sha256(joined.encode()).hexdigest()}


def _gst(record: dict) -> dict[str, Decimal]:
    return {component: number(record[f"ZZ_{component.upper()}_HSL"], component) for component in GST_COMPONENTS}


def _clearing(record: dict) -> tuple[str, Optional[str], Optional[str]]:
    """(clearingStatus, clearingDate, clearingDocumentId) of an open item (MAP-AP-013)."""
    if not record["AUGBL"].strip():
        return "OPEN", None, None
    clearing_date = required_date(record["AUGDT"], "AUGDT")
    year = fiscal_year_of(date.fromisoformat(clearing_date))
    return "CLEARED", clearing_date, f"{record['BUKRS']}-{year}-{alpha_out(record['AUGBL'])}"


def _ageing(net_due: str, ctx: Context, is_open: bool) -> tuple[Optional[int], Optional[str]]:
    if not is_open:
        return None, None  # cleared items are not aged
    days = (ctx.as_of - date.fromisoformat(net_due)).days
    return days, ageing_bucket(days)


# SRC-002 Accounts Payable -> DST-002 payable

def gstin_status(raw: str, country: str) -> tuple[Optional[str], str]:
    """(vendorGstin, gstinStatus) per MAP-AP-004. An invalid GSTIN is not sent, the item is still loaded."""
    gstin = (raw or "").upper().replace(" ", "")
    if gstin and is_valid_gstin(gstin):
        return gstin, "VALID"
    if not gstin and country != "IN":
        return None, "NOT_REGISTERED"  # foreign supplier
    return None, "INVALID_QUARANTINED"


def build_ap(records: list[dict], ctx: Context) -> list[Built]:
    built = []
    for record in records:
        company_code = record["BUKRS"]
        sign = Decimal(-1) if record["SHKZG"] == "H" else Decimal(1)
        amount_lc, amount_tc = number(record["DMBTR"]) * sign, number(record["WRBTR"]) * sign
        status, clearing_date, clearing_document = _clearing(record)
        net_due = required_date(record["NETDT"], "NETDT")
        days, bucket = _ageing(net_due, ctx, status == "OPEN")
        gstin, gstin_state = gstin_status(record["STCD3"], record["LAND1"])
        rate = (abs(amount_lc) / abs(amount_tc)).quantize(Decimal("0.00001")) if amount_tc else Decimal(1)
        gst = None
        if record["BLART"] in ("KR", "KG", "RE"):  # tax only on invoices and credit memos (MAP-AP-012)
            components = _gst(record)
            withheld = number(record["QBSHB"], "QBSHB") * rate  # TDS was deducted from the supplier line
            taxable = max(number(record["DMBTR"]) + withheld - sum(components.values()), Decimal(0))
            gst = {"taxableValue": cents(taxable), **{key: cents(value) for key, value in components.items()}}
        entity = {
            "payableId": line_key(company_code, record["GJAHR"], record["BELNR"], record["BUZEI"]),
            "vendorId": alpha_out(record["LIFNR"]), "vendorName": record["NAME1"].strip()[:140] or "UNKNOWN VENDOR",
            "vendorGstin": gstin, "gstinStatus": gstin_state,
            "vendorPan": gstin[2:12] if gstin else None, "vendorStateCode": gstin[:2] if gstin else None,
            "vendorCountry": record["LAND1"][:2],
            "postingDate": required_date(record["BUDAT"], "BUDAT"),
            "documentDate": required_date(record["BLDAT"], "BLDAT"), "netDueDate": net_due,
            "paymentTerms": record["ZTERM"] or None, "daysPastDue": days, "ageingBucket": bucket,
            "asOfDate": ctx.as_of.isoformat(), "amountLC": cents(amount_lc),
            "debitCreditIndicator": "CREDIT" if sign < 0 else "DEBIT", "localCurrency": record["HWAER"],
            "amountTC": cents(amount_tc), "transactionCurrency": record["WAERS"], "exchangeRate": rate, "gst": gst,
            "clearingStatus": status, "clearingDate": clearing_date, "clearingDocumentId": clearing_document,
            "paymentBlock": False, "paymentBlockReason": None,
            "vendorMsmeCategory": "NONE",  # the source has no MSME flag (MAP-AP-015 default)
            "reconciliationAccount": alpha_out(record["AKONT"]),
        }
        built.append(Built(entity["payableId"], company_code, entity,
                           {"sapDocumentNumber": record["BELNR"], "fiscalYear": record["GJAHR"],
                            "lineItem": record["BUZEI"], "sourceObject": "BSAK" if status == "CLEARED" else "BSIK"},
                           {"amountLC": amount_lc}))
    return built


def check_ap(records: list[dict], ctx: Context) -> list[Finding]:
    findings = []
    for record in records:
        gstin, state = gstin_status(record["STCD3"], record["LAND1"])
        if state == "INVALID_QUARANTINED":
            findings.append(Finding("DQ-008", "ERR-MAP-016", "WARN",
                                    f"vendor {alpha_out(record['LIFNR'])} GSTIN {record['STCD3']!r} invalid; "
                                    "item loaded with gstinStatus INVALID_QUARANTINED", field="STCD3"))
    return findings


# SRC-003 Accounts Receivable -> DST-003 receivable

def build_ar(records: list[dict], ctx: Context) -> list[Built]:
    built = []
    for record in records:
        company_code = record["BUKRS"]
        sign = Decimal(-1) if record["SHKZG"] == "H" else Decimal(1)
        amount_lc, amount_tc = number(record["DMBTR"]) * sign, number(record["WRBTR"]) * sign
        status, clearing_date, clearing_document = _clearing(record)
        net_due = required_date(record["NETDT"], "NETDT")
        days, bucket = _ageing(net_due, ctx, status == "OPEN")
        gstin = (record["STCD3"] or "").upper().replace(" ", "")
        gst = None
        if record["BLART"] in ("DR", "DG"):
            components = _gst(record)
            taxable = max(number(record["DMBTR"]) - sum(components.values()), Decimal(0))
            gst = {"taxableValue": cents(taxable), **{key: cents(value) for key, value in components.items()}}
        sales_order = alpha_out(record["ZUONR"])
        entity = {
            "receivableId": line_key(company_code, record["GJAHR"], record["BELNR"], record["BUZEI"]),
            "customerId": alpha_out(record["KUNNR"]),
            "customerName": record["NAME1"].strip()[:140] or "UNKNOWN CUSTOMER",
            "customerGstin": gstin if gstin and is_valid_gstin(gstin) else None,
            "postingDate": required_date(record["BUDAT"], "BUDAT"),
            "documentDate": required_date(record["BLDAT"], "BLDAT"), "netDueDate": net_due,
            "paymentTerms": record["ZTERM"] or None, "daysPastDue": days, "ageingBucket": bucket,
            "asOfDate": ctx.as_of.isoformat(), "amountLC": cents(amount_lc),
            "debitCreditIndicator": "CREDIT" if sign < 0 else "DEBIT", "localCurrency": record["HWAER"],
            "amountTC": cents(amount_tc), "transactionCurrency": record["WAERS"],
            "dunningLevel": int(record["MANST"] or 0), "lastDunningDate": None, "dunningBlock": False,
            # The source has no FSCM credit data: no limit, exposure is this item's open amount
            "creditLimit": None, "creditSegment": None, "fx": {"isStaleRate": False},
            "creditExposure": cents(amount_lc) if status == "OPEN" else Decimal("0.00"),
            "creditUtilisationPct": None,
            "clearingStatus": status, "clearingDate": clearing_date, "clearingDocumentId": clearing_document,
            "billingDocumentId": alpha_out(record["XBLNR"])[:10] or None,
            "salesOrderId": f"{company_code}-{sales_order}"[:20] if sales_order else None, "gst": gst,
        }
        built.append(Built(entity["receivableId"], company_code, entity,
                           {"sapDocumentNumber": record["BELNR"], "fiscalYear": record["GJAHR"],
                            "lineItem": record["BUZEI"], "sourceObject": "BSAD" if status == "CLEARED" else "BSID"},
                           {"amountLC": amount_lc}))
    return built


def check_ar(records: list[dict], ctx: Context) -> list[Finding]:
    findings = []
    for record in records:
        gstin = (record["STCD3"] or "").upper().replace(" ", "")
        if gstin and not is_valid_gstin(gstin):
            findings.append(Finding("DQ-008", "ERR-MAP-016", "WARN",
                                    f"customer {alpha_out(record['KUNNR'])} GSTIN invalid; sent without GSTIN",
                                    field="STCD3"))
    return findings


# SRC-004 Cost Centres -> DST-004 costCentre, SRC-005 Profit Centres -> DST-005 profitCentre

_CATEGORIES = {"F": "PRODUCTION", "H": "SERVICE", "V": "ADMINISTRATION", "W": "SALES", "E": "R_AND_D"}


def build_costcentre(records: list[dict], ctx: Context) -> list[Built]:
    built = []
    for record in records:
        cost_centre = alpha_out(record["KOSTL"])
        plant = record["KHINR"].split("_")[0]
        entity = {
            "costCentreId": cost_centre, "controllingArea": record["KOKRS"],
            "name": record["KTEXT"].strip() or cost_centre, "description": record["LTEXT"].strip() or None,
            "validFrom": required_date(record["DATAB"], "DATAB"), "validTo": required_date(record["DATBI"], "DATBI"),
            "profitCentre": alpha_out(record["PRCTR"]) or None,
            "category": _CATEGORIES.get(record["KOSAR"], "OTHER"),
            "responsiblePerson": record["VERAK"].strip()[:20] or None, "plant": plant if plant in PLANTS else None,
            "hierarchy": hierarchy(record["ZZ_HIER_PATH"]),
            "isActualPostingBlocked": False, "isPlanPostingBlocked": False,  # no lock flags in the source
        }
        built.append(Built(cost_centre, record["BUKRS"], entity,
                           {"sapDocumentNumber": record["KOSTL"], "fiscalYear": None, "lineItem": None,
                            "sourceObject": "CSKS"}))
    return built


def build_profitcentre(records: list[dict], ctx: Context) -> list[Built]:
    built = []
    for record in records:
        profit_centre = alpha_out(record["PRCTR"])
        entity = {
            "profitCentreId": profit_centre, "name": record["KTEXT"].strip() or profit_centre,
            "description": record["LTEXT"].strip() or None,
            "validFrom": required_date(record["DATAB"], "DATAB"), "validTo": required_date(record["DATBI"], "DATBI"),
            "segment": record["SEGMENT"].strip()[:10] or "UNASSIGNED", "hierarchy": hierarchy(record["ZZ_HIER_PATH"]),
            "companyCodes": [record["BUKRS"]], "responsiblePerson": record["VERAK"].strip()[:20] or None,
            "isLocked": False,
        }
        built.append(Built(profit_centre, record["BUKRS"], entity,
                           {"sapDocumentNumber": record["PRCTR"], "fiscalYear": None, "lineItem": None,
                            "sourceObject": "CEPC"}))
    return built


def check_master(records: list[dict], ctx: Context) -> list[Finding]:
    """DQ-033 validity interval; depth over 7 levels is only a warning (path is kept)."""
    findings = []
    for record in records:
        valid_from, valid_to = sap_date_to_iso(record["DATAB"]), sap_date_to_iso(record["DATBI"])
        if valid_from and valid_to and valid_from > valid_to:
            findings.append(Finding("DQ-033", "ERR-MAP-002", "DLQ", f"validFrom {valid_from} after validTo {valid_to}"))
        if len([node for node in record["ZZ_HIER_PATH"].split("/") if node]) > 7:
            findings.append(Finding("DQ-032", "ERR-MAP-017", "WARN", "hierarchy deeper than 7 levels"))
    return findings


# SRC-006 Material Ledger -> DST-006 materialValuation

def build_matledger(records: list[dict], ctx: Context) -> list[Built]:
    built = []
    for record in records:
        unit = number(record["PEINH"], "PEINH")
        if unit == 0:
            raise TransformationError("ERR-MAP-006", "price unit PEINH is 0")
        standard = number(record["STPRS"]) / unit
        periodic = number(record["PVPRS"]) / unit
        quantity, value = number(record["LBKUM"]), number(record["SALK3"])
        average = value / quantity if quantity else periodic
        # Price difference between actual and standard cost of the stock; no consumption data in the
        # source, so all of it stays in inventory (MAP-ML-007)
        difference = cents((periodic - standard) * quantity) if record["VPRSV"] == "S" else Decimal("0.00")
        period = fiscal_period_to_calendar(int(record["BDATJ"]), int(record["POPER"]))
        material = alpha_out(record["MATNR"])
        entity = {
            "valuationId": f"{record['BWKEY']}-{material}-{record['BWTAR'] or '_'}-{record['BDATJ']}{record['POPER']}",
            "materialId": material, "plant": record["BWKEY"],
            "priceControl": "STANDARD" if record["VPRSV"] == "S" else "MOVING_AVERAGE",
            "standardPricePerUnit": standard.quantize(MICRO), "movingAveragePricePerUnit": average.quantize(MICRO),
            "periodicUnitPrice": periodic.quantize(MICRO), "priceDifferenceLC": difference,
            "exchangeRateDifferenceLC": Decimal("0.00"), "priceDifferenceToInventoryLC": difference,
            "priceDifferenceToConsumptionLC": Decimal("0.00"), "totalStockQty": quantity.quantize(MILLI),
            "totalStockValueLC": cents(value), "baseUnit": record["MEINS"][:3], "fiscalYear": period.fiscalYear,
            "fiscalPeriod": period.fiscalPeriod, "calendarYear": period.calendarYear,
            "calendarMonth": period.calendarMonth,
        }
        built.append(Built(entity["valuationId"], record["BUKRS"], entity,
                           {"sapDocumentNumber": record["KALNR"], "fiscalYear": record["BDATJ"],
                            "lineItem": record["POPER"], "sourceObject": "CKMLCR"},
                           {"totalStockValueLC": value, "totalStockQty": quantity}))
    return built


def check_matledger(records: list[dict], ctx: Context) -> list[Finding]:
    findings = []
    for record in records:
        if record["VPRSV"] == "S" and number(record["PEINH"]) != 0:
            expected = number(record["LBKUM"]) * number(record["STPRS"]) / number(record["PEINH"])
            if abs(number(record["SALK3"]) - expected) > 1:
                findings.append(Finding("DQ-036", "ERR-MAP-022", "WARN",
                                        f"stock value {record['SALK3']} differs from quantity x standard price"))
    return findings


# SRC-007 Purchase Orders -> DST-007 purchaseOrder

_PO_TYPES = {"NB": "STANDARD", "FO": "FRAMEWORK", "UB": "STOCK_TRANSFER"}
_GST_CONDITIONS = {"cgst": "JICG", "sgst": "JISG", "igst": "JIIG", "utgst": "JIUG"}


def build_po(records: list[dict], ctx: Context) -> list[Built]:
    built = []
    for record in records:
        company_code = record["BUKRS"]
        currency = record["WAERS"]
        rate = fx_rate(currency)
        price_unit = number(record["PEINH"], "PEINH")
        if price_unit == 0:
            raise TransformationError("ERR-MAP-006", "price unit PEINH is 0")
        ordered, received = number(record["MENGE"]), number(record["WEMNG"])
        price = number(record["NETPR"]) / price_unit
        net_tc = number(record["NETWR"])
        received_lc = cents(received * price * rate)
        order_date = required_date(record["AEDAT"], "AEDAT")
        conditions = [{"conditionType": "PB00", "rate": price.quantize(MICRO), "valueTC": cents(net_tc),
                       "currency": currency}]
        for component, amount in _gst(record).items():
            if amount > 0 and component in _GST_CONDITIONS:
                conditions.append({"conditionType": _GST_CONDITIONS[component], "rate": Decimal("0"),
                                   "valueTC": cents(amount / rate), "currency": currency})
        if record["LOEKZ"] == "L":
            status = "DELETED"
        elif record["ELIKZ"] == "X":
            status = "DELIVERY_COMPLETED"
        else:
            status = "OPEN"
        order_id = f"{company_code}-{alpha_out(record['EBELN'])}"
        entity = {
            "purchaseOrderId": order_id, "purchaseOrderItemId": f"{order_id}-{record['EBELP']}",
            "vendorId": alpha_out(record["LIFNR"]), "orderType": _PO_TYPES.get(record["BSART"], "OTHER"),
            "purchasingOrg": record["EKORG"], "purchasingGroup": record["EKGRP"], "orderDate": order_date,
            "materialId": alpha_out(record["MATNR"]) or None, "itemText": record["TXZ01"][:40] or None,
            "plant": record["WERKS"] if record["WERKS"] in PLANTS else None, "accountAssignment": None,
            "orderedQty": ordered.quantize(MILLI), "unit": record["MEINS"][:3], "netPricePerUnit": price.quantize(MICRO),
            "netValueTC": cents(net_tc), "transactionCurrency": currency, "netValueLC": cents(net_tc * rate),
            "fx": {"rate": rate, "rateDate": order_date, "isStaleRate": False}, "pricingConditions": conditions,
            "deliveryDate": sap_date_to_iso(record["EINDT"]), "openQty": max(ordered - received, Decimal(0)).quantize(MILLI),
            # No invoice history (EKBE) in the source: everything received is not invoiced yet
            "grQty": received.quantize(MILLI), "grValueLC": received_lc, "irQty": Decimal("0.000"),
            "irValueLC": Decimal("0.00"), "grIrBalanceLC": received_lc,
            "grIrStatus": "GR_NOT_INVOICED" if received_lc > 0 else "BALANCED", "itemStatus": status,
        }
        built.append(Built(entity["purchaseOrderItemId"], company_code, entity,
                           {"sapDocumentNumber": record["EBELN"], "fiscalYear": None, "lineItem": record["EBELP"],
                            "sourceObject": "EKPO"},
                           {"netValueTC": net_tc, "grQty": received}))
    return built


def check_po(records: list[dict], ctx: Context) -> list[Finding]:
    findings = []
    for record in records:
        ordered, received = number(record["MENGE"]), number(record["WEMNG"])
        if ordered <= 0:
            findings.append(Finding("DQ-040", "ERR-MAP-018", "DLQ", f"item {record['EBELP']} ordered quantity {ordered}"))
        elif received > ordered:
            findings.append(Finding("DQ-037", "ERR-MAP-022", "WARN", f"item {record['EBELP']} over-delivered"))
    return findings


# SRC-008 Sales Orders -> DST-008 salesOrder

_SO_TYPES = {"OR": "STANDARD", "ZOR": "STANDARD", "ZEX": "STANDARD", "RE": "RETURN", "KB": "CONSIGNMENT"}
# Overall status only (the source has no delivery/billing status): A open, B partly delivered, C complete
_SO_STAGES = {"A": "BOOKED", "B": "PARTIALLY_DELIVERED", "C": "COMPLETED"}


def build_so(records: list[dict], ctx: Context) -> list[Built]:
    built = []
    for record in records:
        company_code = record["BUKRS_VF"]
        currency = record["WAERK"]
        rate = fx_rate(currency)
        net_tc = number(record["NETWR"])
        confirmed = number(record["BMENG"])
        created_on = required_date(record["ERDAT"], "ERDAT")
        time_text = record["ERZET"]
        order_id = f"{company_code}-{alpha_out(record['VBELN'])}"
        stage = "CANCELLED" if record["ABGRU"].strip() else _SO_STAGES.get(record["GBSTA"], "BOOKED")
        entity = {
            "salesOrderId": order_id, "salesOrderItemId": f"{order_id}-{record['POSNR']}",
            "customerId": alpha_out(record["KUNNR"]), "orderType": _SO_TYPES.get(record["AUART"], "OTHER"),
            "salesArea": f"{record['VKORG']}/{record['VTWEG']}/{record['SPART']}",
            "materialId": alpha_out(record["MATNR"]), "itemText": record["ARKTX"][:40] or None,
            "orderedQty": number(record["KWMENG"]).quantize(MILLI), "unit": record["VRKME"][:3],
            "plant": record["WERKS"], "netValueTC": cents(net_tc), "transactionCurrency": currency,
            "netValueLC": cents(net_tc * rate), "fx": {"rate": rate, "rateDate": created_on, "isStaleRate": False},
            "confirmedDeliveryDate": sap_date_to_iso(record["EDATU"]) if confirmed > 0 else None,
            "confirmedQty": confirmed.quantize(MILLI), "revenueRecognitionStage": stage,
            "createdAt": f"{created_on}T{time_text[:2]}:{time_text[2:4]}:{time_text[4:6]}+05:30",
            "profitCentre": None,
        }
        built.append(Built(entity["salesOrderItemId"], company_code, entity,
                           {"sapDocumentNumber": record["VBELN"], "fiscalYear": None, "lineItem": record["POSNR"],
                            "sourceObject": "VBAP"},
                           {"netValueTC": net_tc}))
    return built


def check_so(records: list[dict], ctx: Context) -> list[Finding]:
    findings = []
    for record in records:
        if number(record["BMENG"]) > number(record["KWMENG"]):
            findings.append(Finding("DQ-040", "ERR-MAP-022", "WARN", f"item {record['POSNR']} confirmed > ordered"))
    return findings


# SRC-009 Fixed Assets -> DST-009 fixedAsset

def build_fixedasset(records: list[dict], ctx: Context) -> list[Built]:
    built = []
    for record in records:
        company_code = record["BUKRS"]
        acquisition, book_value = number(record["KANSW"]), number(record["ZZ_NBV"])
        capitalised, deactivated = sap_date_to_iso(record["AKTIV"]), sap_date_to_iso(record["DEAKT"])
        if deactivated:
            status = "RETIRED"
        elif not capitalised:
            status = "UNDER_CONSTRUCTION"
        else:
            status = "ACTIVE"
        asset_class = alpha_out(record["ANLKL"])
        entity = {
            "assetId": f"{company_code}-{alpha_out(record['ANLN1'])}-{alpha_out(record['ANLN2'])}",
            "assetClass": asset_class, "description": record["TXT50"][:50], "capitalisationDate": capitalised,
            "deactivationDate": deactivated, "status": status, "depreciationMethod": "STRAIGHT_LINE",
            "depreciationArea": record["AFABE"], "depreciationKey": "LINA",
            "usefulLifeMonths": ASSET_CLASS_LIFE_MONTHS.get(record["ANLKL"], 0),
            "acquisitionValueLC": cents(acquisition), "accumulatedDepreciationLC": cents(acquisition - book_value),
            "netBookValueLC": cents(book_value), "periodDepreciationLC": cents(abs(number(record["NAFAZ"]))),
            "fiscalYear": fiscal_label(record["GJAHR"]), "fiscalPeriod": int(record["PERAF"]),
            "costCentre": alpha_out(record["KOSTL"]) or None, "profitCentre": alpha_out(record["PRCTR"]) or None,
            "plant": record["WERKS"] if record["WERKS"] in PLANTS else None,
        }
        key = f"{entity['assetId']}|{entity['depreciationArea']}|{entity['fiscalYear']}|{entity['fiscalPeriod']:02d}"
        built.append(Built(key, company_code, entity,
                           {"sapDocumentNumber": record["ANLN1"], "fiscalYear": record["GJAHR"],
                            "lineItem": record["PERAF"], "sourceObject": "ANLP"},
                           {"netBookValueLC": book_value, "acquisitionValueLC": acquisition}))
    return built


def check_fixedasset(records: list[dict], ctx: Context) -> list[Finding]:
    """DQ-038: accumulated depreciation within the acquisition value and a net book value >= 0."""
    findings = []
    for record in records:
        acquisition, book_value = number(record["KANSW"]), number(record["ZZ_NBV"])
        if book_value < 0 or book_value > acquisition:
            findings.append(Finding("DQ-038", "ERR-MAP-022", "BLOCK",
                                    f"asset {alpha_out(record['ANLN1'])}: NBV {book_value} outside 0..{acquisition}"))
    return findings


# SRC-010 Bank Statements -> DST-010 bankTransaction

def _bank_type(record: dict) -> str:
    if record["VGEXT"] == "CHG":
        return "FEE"
    if record["VGEXT"] in ("NEFT", "RTGS", "IMPS", "NTRF"):
        return "INCOMING_TRANSFER" if record["EPVOZ"] == "H" else "OUTGOING_TRANSFER"
    return "OTHER"


def _bank_amount(record: dict) -> Decimal:
    """Signed amount: money out (EPVOZ S) is negative (MAP-BNK-004)."""
    amount = number(record["KWBTR"])
    return -amount if record["EPVOZ"] == "S" else amount


def build_bank(records: list[dict], ctx: Context) -> list[Built]:
    built = []
    for record in records:
        company_code = record["BUKRS"]
        amount = _bank_amount(record)
        posted = record["VB1OK"] == "X"
        entity = {
            "bankTransactionId": f"{company_code}-{alpha_out(record['KUKEY'])}-{record['ESNUM']}",
            "houseBankId": record["HBKID"], "bankAccountId": f"{record['HBKID']}-{record['HKTID']}"[:11],
            "statementNumber": record["AZNUM"], "statementDate": required_date(record["AZDAT"], "AZDAT"),
            "accountCurrency": record["WAERS"], "sourceFormat": "MT940", "amount": cents(amount),
            "direction": "INFLOW" if amount > 0 else "OUTFLOW", "transactionType": _bank_type(record),
            "externalCode": record["VGEXT"] or None, "valueDate": required_date(record["VALUT"], "VALUT"),
            "bookingDate": required_date(record["BUDAT"], "BUDAT"),
            "clearingStatus": "POSTED_NOT_CLEARED" if posted else "OPEN",
            "glDocumentId": f"{company_code}-{record['GJAHR']}-{alpha_out(record['BELNR'])}" if record["BELNR"] else None,
            "counterpartyName": record["ZZ_PARTNER_NAME"][:140] or None,
            "reference": record["ZZ_BANK_REFERENCE"][:35] or None, "chequeNumber": None, "narrative": None,
            "statement": {"openingBalance": cents(number(record["SSBTR"])),
                          "closingBalance": cents(number(record["ESBTR"]))},
        }
        built.append(Built(entity["bankTransactionId"], company_code, entity,
                           {"sapDocumentNumber": record["KUKEY"], "fiscalYear": record["GJAHR"] or None,
                            "lineItem": record["ESNUM"], "sourceObject": "FEBEP"},
                           {"amount": amount}))
    return built


def check_bank(records: list[dict], ctx: Context) -> list[Finding]:
    """DQ-031: opening balance + all lines = closing balance, per statement (the unit is one statement)."""
    findings = []
    statements: dict[str, list[dict]] = {}
    for record in records:
        statements.setdefault(record["KUKEY"], []).append(record)
    for key, lines in statements.items():
        opening, closing = number(lines[0]["SSBTR"]), number(lines[0]["ESBTR"])
        if opening + sum(_bank_amount(line) for line in lines) != closing:
            findings.append(Finding("DQ-031", "ERR-MAP-022", "BLOCK",
                                    f"statement {alpha_out(key)}: opening + lines != closing balance"))
    return findings


# SRC-011 Budget vs Actual -> DST-011 budgetActual (plan and actual rows of one key form one record)

def build_budget(records: list[dict], ctx: Context) -> list[Built]:
    first = records[0]
    plan = sum((number(row["WKG"]) for row in records if row["WRTTP"] == "01"), Decimal(0))
    actual = sum((number(row["WKG"]) for row in records if row["WRTTP"] == "04"), Decimal(0))
    variance = actual - plan
    period = fiscal_period_to_calendar(int(first["GJAHR"]), int(first["PERIO"]))
    cost_centre, cost_element = alpha_out(first["KOSTL"]), alpha_out(first["KSTAR"])
    entity = {
        "budgetActualId": f"MCCA-{cost_centre}-{cost_element}-{first['GJAHR']}-{first['PERIO']}-{first['VERSN']}",
        "costCentre": cost_centre, "costElement": cost_element, "fiscalYear": period.fiscalYear,
        "fiscalPeriod": period.fiscalPeriod, "isSpecialPeriod": period.isSpecialPeriod,
        "adjustmentPeriod": period.adjustmentPeriod, "calendarYear": period.calendarYear,
        "calendarMonth": period.calendarMonth, "planAmountLC": cents(plan), "actualAmountLC": cents(actual),
        "planVersion": first["VERSN"], "varianceLC": cents(variance),
        "variancePct": (variance * 100 / plan).quantize(CENT, rounding=ROUND_HALF_EVEN) if plan else None,
    }
    return [Built(entity["budgetActualId"], first["BUKRS"], entity,
                  {"sapDocumentNumber": first["OBJNR"], "fiscalYear": first["GJAHR"], "lineItem": first["PERIO"],
                   "sourceObject": first["ZZ_SOURCE"]},
                  {"planAmountLC": plan, "actualAmountLC": actual})]


def check_budget(records: list[dict], ctx: Context) -> list[Finding]:
    """DQ-018: the cost centre must exist in the cost centre master."""
    cost_centre = alpha_out(records[0]["KOSTL"])
    if not records[0]["OBJNR"].startswith("KS") or cost_centre not in COST_CENTRES:
        return [Finding("DQ-018", "ERR-MAP-003", "BLOCK", f"cost centre {cost_centre} not in master data")]
    return []


# SRC-012 Inventory -> DST-012 inventoryPosition

def _material_type(material: str) -> str:
    """No MTART in the source; the material number prefix tells the type."""
    if material.startswith("RM-"):
        return "RAW"
    if material.startswith("FG-"):
        return "FINISHED"
    return "OTHER"


def build_inventory(records: list[dict], ctx: Context) -> list[Built]:
    built = []
    snapshot = ctx.as_of.isoformat()
    for record in records:
        price_unit = number(record["PEINH"], "PEINH")
        if price_unit == 0:
            raise TransformationError("ERR-MAP-006", "price unit PEINH is 0")
        unit_value = number(record["STPRS"] if record["VPRSV"] == "S" else record["VERPR"]) / price_unit
        quantities = {name: number(record[sap]) for name, sap in (
            ("unrestrictedQty", "LABST"), ("qualityInspectionQty", "INSME"), ("blockedQty", "SPEME"),
            ("returnsQty", "RETME"), ("inTransferQty", "UMLME"))}
        material = alpha_out(record["MATNR"])
        entity = {
            "inventoryPositionId": f"{record['WERKS']}-{record['LGORT']}-{material}-{snapshot}",
            "materialId": material, "plant": record["WERKS"], "storageLocation": record["LGORT"],
            "snapshotDate": snapshot, **{name: value.quantize(MILLI) for name, value in quantities.items()},
            "unitValueLC": unit_value.quantize(MICRO), "stockValueLC": cents(sum(quantities.values()) * unit_value),
            "baseUnit": record["MEINS"][:3], "materialType": _material_type(material),
        }
        built.append(Built(entity["inventoryPositionId"], record["BUKRS"], entity,
                           {"sapDocumentNumber": record["MATNR"], "fiscalYear": None, "lineItem": None,
                            "sourceObject": "MARD"},
                           {"unrestrictedQty": quantities["unrestrictedQty"]}))
    return built


def check_inventory(records: list[dict], ctx: Context) -> list[Finding]:
    findings = []
    for record in records:
        for sap_field in ("LABST", "INSME", "SPEME", "RETME", "UMLME"):
            if number(record[sap_field]) < 0:
                findings.append(Finding("DQ-012", "ERR-MAP-001", "DLQ", f"{sap_field} is negative", field=sap_field))
    return findings
