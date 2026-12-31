"""Pydantic models of the FinSight journal entry batch API (the JSON we send to FinSight).

They mirror the JSON Schema components in api/API_FinSight_Destination.yaml. Mock FinSight validates
every request against them, and the transformer validates its own output with them. Field names are
the JSON keys on the wire, which is why they are camelCase.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

# Formats of ids, for example document "MC01-2025-100000123" and batch "BATCH-GL-202504011030-001"
DOC_ID = r"^[A-Z0-9]{2,6}-\d{4}-\d{1,10}$"
LINE_ID = r"^[A-Z0-9]{2,6}-\d{4}-\d{1,10}-\d{3,6}$"
BATCH_ID = r"^BATCH-[A-Z]{2,3}-\d{12}-\d{3}$"
CURRENCY = r"^[A-Z]{3}$"

Amount = Annotated[Decimal, Field(max_digits=17, decimal_places=2)]
NonNegAmount = Annotated[Decimal, Field(ge=0, max_digits=17, decimal_places=2)]

DocumentType = Literal[
    "GENERAL_JOURNAL", "CLEARING", "VENDOR_INVOICE", "VENDOR_CREDIT_MEMO", "VENDOR_PAYMENT",
    "INVOICE_RECEIPT", "GOODS_RECEIPT", "GOODS_ISSUE", "GOODS_ISSUE_DELIVERY", "CUSTOMER_INVOICE",
    "CUSTOMER_CREDIT_MEMO", "CUSTOMER_PAYMENT", "BILLING_TRANSFER", "ASSET_POSTING", "DEPRECIATION",
    "BANK_STATEMENT", "OTHER",
]


class _StrictModel(BaseModel):
    """Base model that rejects unknown fields."""

    model_config = ConfigDict(extra="forbid")


class Lineage(_StrictModel):
    """Where a journal entry line came from in SAP and which pipeline batch carried it."""

    sapDocumentNumber: str = Field(max_length=40)
    companyCode: Literal["MC01", "MC02", "MC03"]
    fiscalYear: Optional[str] = Field(pattern=r"^\d{4}$")
    lineItem: Optional[str] = Field(max_length=6)
    extractionBatchId: str = Field(pattern=BATCH_ID)
    kafkaOffset: str = Field(pattern=r"^[a-z0-9._-]+:\d+:\d+$")
    transformVersion: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    finsightRecordId: Optional[str] = None
    sourceEndpoint: Optional[str] = Field(default=None, pattern=r"^SRC-\d{3}$")
    sourceObject: Optional[str] = Field(default=None, max_length=30)
    extractedAt: Optional[datetime] = None


class JournalEntryGst(_StrictModel):
    """GST breakdown of a line. isItcEligible means the GST paid can be claimed back."""

    taxCode: str = Field(max_length=2)
    taxableValue: NonNegAmount
    cgst: NonNegAmount
    sgst: NonNegAmount
    igst: NonNegAmount
    utgst: NonNegAmount
    cess: NonNegAmount
    isItcEligible: bool


class JournalEntry(_StrictModel):
    """One journal entry line in FinSight format."""

    tenantId: str = Field(pattern=r"^TNT-MER-MC0[1-3](-SBX)?$")
    companyCode: Literal["MC01", "MC02", "MC03"]
    documentId: str = Field(pattern=DOC_ID, max_length=30)
    lineItemId: str = Field(pattern=LINE_ID, max_length=40)
    postingDate: date
    documentDate: date
    fiscalYear: str = Field(pattern=r"^FY\d{4}-\d{2}$")
    fiscalPeriod: int = Field(ge=1, le=12)
    isSpecialPeriod: bool
    adjustmentPeriod: Optional[int] = Field(ge=13, le=16)
    calendarYear: int
    calendarMonth: int = Field(ge=1, le=12)
    documentType: DocumentType
    isReversal: bool
    isReversed: bool = False
    reversedDocumentId: Optional[str] = Field(default=None, pattern=DOC_ID)
    glAccount: str = Field(max_length=10)
    accountClass: Literal["ASSET", "LIABILITY", "EQUITY", "REVENUE", "EXPENSE"]
    debitCreditIndicator: Literal["DEBIT", "CREDIT"]
    isNegativePosting: bool
    amountLC: Amount
    amountTC: Amount
    amountGC: Amount
    localCurrency: str = Field(pattern=CURRENCY)
    transactionCurrency: str = Field(pattern=CURRENCY)
    groupCurrency: str = Field(pattern=CURRENCY)
    costCentre: Optional[str] = Field(default=None, max_length=10)
    profitCentre: Optional[str] = Field(default=None, max_length=10)
    segment: Optional[str] = Field(default=None, max_length=10)
    tradingPartner: Optional[str] = Field(default=None, max_length=6)
    taxComponent: Optional[Literal["CGST", "SGST", "IGST", "UTGST", "CESS"]] = None
    gst: Optional[JournalEntryGst] = None
    lineage: Lineage


class JournalEntryRecord(_StrictModel):
    """One record of a batch request: the entry plus what to do with it (UPSERT or DELETE)."""

    idempotencyKey: str = Field(pattern=r"^[a-f0-9]{64}$")
    changeType: Literal["UPSERT", "DELETE"]
    journalEntry: JournalEntry


class JournalEntryBatchRequest(_StrictModel):
    """Body of one FinSight batch call (1 to 1000 records)."""

    batchId: str = Field(pattern=BATCH_ID)
    sourceSystem: Literal["S4H-MER-PRD", "S4H-MER-QAS", "S4H-MER-DEV"]
    domain: Literal["gl"]
    extractedAt: Optional[datetime] = None
    recordCount: int = Field(ge=1, le=1000)
    callbackUrl: Optional[str] = None
    records: list[JournalEntryRecord] = Field(min_length=1, max_length=1000)
