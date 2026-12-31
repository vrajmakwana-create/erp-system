"""Master data and lookup tables shared by mock SAP (to generate data) and the transformer (to
validate it). In production these come from SAP master data; here they are a small fixed set.
"""
from __future__ import annotations

from datetime import date

from sim.common.time_windows import Schedule

DOMAIN = "gl"
PROVIDER_GL = "ZI_JOURNALENTRYITEM_ODP"
GL_SCHEDULE = Schedule(tier=1, offset_minutes=0)  # HH:00 and HH:30 IST (api/API_SAP_Source.yaml)
# Freshness SLA per tier in seconds (D5, D6 integration_freshness_sla_seconds): 45 min, 60 min, 1 day
FRESHNESS_SLA_SECONDS = {1: 2700, 2: 3600, 3: 86400}
PLANNED_PAUSES = ("batch_window", "catchup_grace", "sap_maintenance")  # reported by integration_domain_paused
SOURCE_SYSTEM = {"DEV": "S4H-MER-DEV", "QAS": "S4H-MER-QAS", "PRD": "S4H-MER-PRD"}
TRANSFORM_VERSION = "1.0.0"

# Kafka topic names. Locally each message is a row in fde_integration.message_queue.
TOPIC_RAW = "sap.raw.gl.v1"
TOPIC_READY = "finsight.ready.gl.v1"
TOPIC_DLQ = "dlq.gl.v1"
TOPIC_BEQ = "beq.gl.v1"  # business exception queue (data-quality quarantine)

COMPANY_CODES: dict[str, dict] = {
    "MC01": {"plants": ["PL01", "PL02", "PL03"], "bupla": "MH01", "gst_state": "27"},
    "MC02": {"plants": ["PL04", "PL05"], "bupla": "GJ01", "gst_state": "24"},
    "MC03": {"plants": ["PL06", "PL07"], "bupla": "TN01", "gst_state": "33"},
}

_TENANTS = {"MC01": "TNT-MER-MC01", "MC02": "TNT-MER-MC02", "MC03": "TNT-MER-MC03"}


def tenant_for(company_code: str, environment: str) -> str | None:
    """FinSight tenant id of a company code (None if unknown), with a -SBX suffix outside PRD."""
    base = _TENANTS.get(company_code)
    if base is None:
        return None
    return base if environment == "PRD" else f"{base}-SBX"


def all_tenants(environment: str) -> list[str]:
    """Tenant ids of all company codes for `environment`."""
    return [tenant_for(company_code, environment) for company_code in _TENANTS]  # type: ignore[misc]


# Chart of accounts MCOA: GL account without leading zeros -> (accountClass, description)
COA: dict[str, tuple[str, str]] = {
    "113100": ("ASSET", "Bank - HDFC current account"),
    "135110": ("ASSET", "CGST input credit"),
    "135120": ("ASSET", "SGST input credit"),
    "135130": ("ASSET", "IGST input credit"),
    "140000": ("ASSET", "Trade receivables (reconciliation)"),
    "211000": ("LIABILITY", "Trade payables (reconciliation)"),
    "219000": ("LIABILITY", "Accrued expenses"),
    "235110": ("LIABILITY", "CGST output"),
    "235120": ("LIABILITY", "SGST output"),
    "235130": ("LIABILITY", "IGST output"),
    "400000": ("REVENUE", "Domestic sales - finished goods"),
    "500000": ("EXPENSE", "Raw material consumption"),
    "610200": ("EXPENSE", "Repairs and maintenance - machinery"),
    "620000": ("EXPENSE", "Power and fuel"),
}

# Cost centres of controlling area MCCA -> (valid from, valid to). Checked by rule DQ-018.
COST_CENTRES: dict[str, tuple[date, date]] = {
    "110100": (date(2020, 1, 1), date(9999, 12, 31)),
    "110200": (date(2020, 1, 1), date(9999, 12, 31)),
    "120100": (date(2020, 1, 1), date(9999, 12, 31)),
    "130100": (date(2020, 1, 1), date(9999, 12, 31)),
    "210100": (date(2021, 4, 1), date(9999, 12, 31)),
    "310100": (date(2021, 4, 1), date(9999, 12, 31)),
}
PROFIT_CENTRES = {"101000", "102000", "201000", "301000"}

# SAP document type (BLART) -> FinSight documentType
DOC_TYPE_MAP: dict[str, str] = {
    "SA": "GENERAL_JOURNAL",
    "AB": "CLEARING",
    "KR": "VENDOR_INVOICE",
    "KG": "VENDOR_CREDIT_MEMO",
    "KZ": "VENDOR_PAYMENT",
    "RE": "INVOICE_RECEIPT",
    "WE": "GOODS_RECEIPT",
    "WA": "GOODS_ISSUE",
    "WL": "GOODS_ISSUE_DELIVERY",
    "DR": "CUSTOMER_INVOICE",
    "DG": "CUSTOMER_CREDIT_MEMO",
    "DZ": "CUSTOMER_PAYMENT",
    "RV": "BILLING_TRANSFER",
    "AA": "ASSET_POSTING",
    "AF": "DEPRECIATION",
    "ZB": "BANK_STATEMENT",
}

# GST transaction key (SAP field KTOSL) -> GST component. JI* keys are input tax, JO* output tax.
GST_KTOSL: dict[str, str] = {
    "JIC": "cgst", "JIS": "sgst", "JII": "igst", "JIU": "utgst",
    "JOC": "cgst", "JOS": "sgst", "JOI": "igst", "JOU": "utgst",
}
INPUT_TAX_CODES = {"G1", "G2"}  # input tax codes: GST paid can be claimed back (ITC)

ISO_4217 = {"INR", "USD", "EUR", "GBP", "JPY", "KWD", "BHD", "SGD", "AED", "CNY"}
# Common misspellings of INR and their correction (data-quality rule DQ-006)
CURRENCY_TYPOS = {"RS": "INR", "RS.": "INR", "INR.": "INR", "RUPEES": "INR"}

# INR per unit of foreign currency (stand-in for the SAP rate table TCURR, rate type M)
FX_RATES_TO_INR = {"INR": "1", "USD": "83.25", "EUR": "90.10"}

# Asset class -> useful life in months (straight-line depreciation, Companies Act Schedule II)
ASSET_CLASS_LIFE_MONTHS = {"2000": 360, "3000": 120, "4000": 60}
