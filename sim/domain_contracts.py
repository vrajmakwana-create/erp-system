"""Pydantic models of the FinSight batch APIs DST-002 to DST-012 (DST-001 journal entries is in contracts.py).

They mirror the schemas in api/API_FinSight_Destination.yaml. Mock FinSight validates every request with
them and the transformer validates its own output with them. `ENDPOINTS` lists, per domain, the resource
path, the record field, the OAuth scope and the business key FinSight uses to identify a record.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from sim.contracts import BATCH_ID, CURRENCY, DOC_ID, LINE_ID, Lineage

TENANT = r"^TNT-MER-MC0[1-3](-SBX)?$"
CompanyCode = Literal["MC01", "MC02", "MC03"]
Plant = Literal["PL01", "PL02", "PL03", "PL04", "PL05", "PL06", "PL07"]
NonNeg = Annotated[Decimal, Field(ge=0)]
Amount = Annotated[Decimal, Field(max_digits=17, decimal_places=2)]
NonNegAmount = Annotated[Decimal, Field(ge=0, max_digits=17, decimal_places=2)]
FiscalYearLabel = Annotated[str, Field(pattern=r"^FY\d{4}-\d{2}$")]
Period = Annotated[int, Field(ge=1, le=12)]
AgeingBucket = Literal["NOT_DUE", "D0_30", "D31_60", "D61_90", "D91_180", "D180_PLUS"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Entity(_Strict):
    tenantId: str = Field(pattern=TENANT)
    companyCode: CompanyCode
    lineage: Lineage


class GstAmounts(_Strict):
    taxableValue: NonNegAmount
    cgst: NonNegAmount
    sgst: NonNegAmount
    igst: NonNegAmount
    utgst: NonNegAmount
    cess: NonNegAmount


class Hierarchy(_Strict):
    level1: str = Field(max_length=24)
    level2: str = Field(max_length=24)
    level3: str = Field(max_length=24)
    level4: str = Field(max_length=24)
    level5: str = Field(max_length=24)
    level6: str = Field(max_length=24)
    level7: str = Field(max_length=24)
    path: str = Field(max_length=400)
    depth: int = Field(ge=1)
    isOrphan: Optional[bool] = None
    version: Optional[str] = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class Fx(_Strict):
    rate: Optional[NonNeg]
    rateDate: Optional[date]
    isStaleRate: bool


class Payable(_Entity):
    payableId: str = Field(pattern=LINE_ID, max_length=40)
    vendorId: str = Field(max_length=10)
    vendorName: str = Field(max_length=140)
    vendorGstin: Optional[str] = Field(default=None, pattern=r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
    gstinStatus: Literal["VALID", "NOT_REGISTERED", "INVALID_QUARANTINED"]
    vendorPan: Optional[str] = Field(default=None, pattern=r"^[A-Z]{5}[0-9]{4}[A-Z]$")
    vendorStateCode: Optional[str] = Field(default=None, pattern=r"^\d{2}$")
    vendorCountry: str = Field(pattern=r"^[A-Z]{2}$")
    postingDate: date
    documentDate: date
    netDueDate: date
    paymentTerms: Optional[str] = Field(default=None, max_length=4)
    daysPastDue: Optional[int] = None
    ageingBucket: Optional[AgeingBucket] = None
    asOfDate: date
    amountLC: Amount
    debitCreditIndicator: Literal["DEBIT", "CREDIT"]
    localCurrency: str = Field(pattern=CURRENCY)
    amountTC: Amount
    transactionCurrency: str = Field(pattern=CURRENCY)
    exchangeRate: Optional[NonNeg] = None
    gst: Optional[GstAmounts] = None
    clearingStatus: Literal["OPEN", "CLEARED"]
    clearingDate: Optional[date] = None
    clearingDocumentId: Optional[str] = Field(default=None, pattern=DOC_ID, max_length=30)
    paymentBlock: bool
    paymentBlockReason: Optional[str] = Field(default=None, max_length=1)
    vendorMsmeCategory: Literal["MICRO", "SMALL", "MEDIUM", "NONE"]
    reconciliationAccount: str = Field(max_length=10)


class ReceivableFx(_Strict):
    isStaleRate: bool


class Receivable(_Entity):
    receivableId: str = Field(pattern=LINE_ID, max_length=40)
    customerId: str = Field(max_length=10)
    customerName: str = Field(max_length=140)
    customerGstin: Optional[str] = Field(default=None, pattern=r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
    postingDate: date
    documentDate: date
    netDueDate: date
    paymentTerms: Optional[str] = Field(default=None, max_length=4)
    daysPastDue: Optional[int] = None
    ageingBucket: Optional[AgeingBucket] = None
    asOfDate: date
    amountLC: Amount
    debitCreditIndicator: Literal["DEBIT", "CREDIT"]
    localCurrency: str = Field(pattern=CURRENCY)
    amountTC: Amount
    transactionCurrency: str = Field(pattern=CURRENCY)
    dunningLevel: int = Field(ge=0, le=9)
    lastDunningDate: Optional[date] = None
    dunningBlock: bool
    creditLimit: Optional[NonNegAmount] = None
    creditSegment: Optional[str] = Field(default=None, max_length=10)
    fx: Optional[ReceivableFx] = None
    creditExposure: Amount
    creditUtilisationPct: Optional[Decimal] = None
    clearingStatus: Literal["OPEN", "CLEARED"]
    clearingDate: Optional[date] = None
    clearingDocumentId: Optional[str] = Field(default=None, pattern=DOC_ID, max_length=30)
    billingDocumentId: Optional[str] = Field(default=None, max_length=10)
    salesOrderId: Optional[str] = Field(default=None, max_length=20)
    gst: Optional[GstAmounts] = None


class CostCentre(_Entity):
    costCentreId: str = Field(max_length=10)
    controllingArea: Literal["MCCA"]
    name: str = Field(max_length=40)
    description: Optional[str] = Field(default=None, max_length=40)
    validFrom: date
    validTo: date
    profitCentre: Optional[str] = Field(default=None, max_length=10)
    category: Literal["PRODUCTION", "SERVICE", "ADMINISTRATION", "SALES", "R_AND_D", "OTHER"]
    responsiblePerson: Optional[str] = Field(default=None, max_length=20)
    plant: Optional[Plant] = None
    hierarchy: Hierarchy
    isActualPostingBlocked: bool
    isPlanPostingBlocked: bool


class ProfitCentre(_Entity):
    profitCentreId: str = Field(max_length=10)
    name: str = Field(max_length=40)
    description: Optional[str] = Field(default=None, max_length=40)
    validFrom: date
    validTo: date
    segment: str = Field(max_length=10)
    hierarchy: Hierarchy
    companyCodes: list[CompanyCode] = Field(min_length=1)
    responsiblePerson: Optional[str] = Field(default=None, max_length=20)
    isLocked: bool


class MaterialValuation(_Entity):
    valuationId: str = Field(max_length=70)
    materialId: str = Field(max_length=40)
    plant: Plant
    priceControl: Literal["STANDARD", "MOVING_AVERAGE"]
    standardPricePerUnit: NonNeg
    movingAveragePricePerUnit: NonNeg
    periodicUnitPrice: Optional[NonNeg] = None
    priceDifferenceLC: Amount
    exchangeRateDifferenceLC: Amount
    priceDifferenceToInventoryLC: Amount
    priceDifferenceToConsumptionLC: Amount
    totalStockQty: Decimal
    totalStockValueLC: Amount
    baseUnit: str = Field(max_length=3)
    fiscalYear: FiscalYearLabel
    fiscalPeriod: Period
    calendarYear: int
    calendarMonth: Period


class PricingCondition(_Strict):
    conditionType: str = Field(max_length=4)
    rate: Decimal
    valueTC: Decimal
    currency: str = Field(pattern=CURRENCY)


class PurchaseOrder(_Entity):
    purchaseOrderId: str = Field(pattern=r"^[A-Z0-9]{2,6}-\d{1,10}$")
    purchaseOrderItemId: str = Field(pattern=r"^[A-Z0-9]{2,6}-\d{1,10}-\d{5}$")
    vendorId: str = Field(max_length=10)
    orderType: Literal["STANDARD", "FRAMEWORK", "STOCK_TRANSFER", "OTHER"]
    purchasingOrg: str = Field(max_length=4)
    purchasingGroup: str = Field(max_length=3)
    orderDate: date
    materialId: Optional[str] = Field(default=None, max_length=40)
    itemText: Optional[str] = Field(default=None, max_length=40)
    plant: Optional[Plant] = None
    accountAssignment: Optional[str] = Field(default=None, max_length=1)
    orderedQty: NonNeg
    unit: str = Field(max_length=3)
    netPricePerUnit: Decimal
    netValueTC: Amount
    transactionCurrency: str = Field(pattern=CURRENCY)
    netValueLC: Amount
    fx: Fx
    pricingConditions: list[PricingCondition]
    deliveryDate: Optional[date] = None
    openQty: NonNeg
    grQty: NonNeg
    grValueLC: Amount
    irQty: Decimal
    irValueLC: Amount
    grIrBalanceLC: Amount
    grIrStatus: Literal["BALANCED", "GR_NOT_INVOICED", "INVOICED_NOT_RECEIVED"]
    itemStatus: Literal["OPEN", "DELIVERY_COMPLETED", "DELETED"]


class SalesOrder(_Entity):
    salesOrderId: str = Field(pattern=r"^[A-Z0-9]{2,6}-\d{1,10}$")
    salesOrderItemId: str = Field(pattern=r"^[A-Z0-9]{2,6}-\d{1,10}-\d{6}$")
    customerId: str = Field(max_length=10)
    orderType: Literal["STANDARD", "RETURN", "CONSIGNMENT", "OTHER"]
    salesArea: str = Field(pattern=r"^[A-Z0-9]{1,4}/[A-Z0-9]{2}/[A-Z0-9]{2}$")
    materialId: str = Field(max_length=40)
    itemText: Optional[str] = Field(default=None, max_length=40)
    orderedQty: Decimal
    unit: str = Field(max_length=3)
    plant: Plant
    netValueTC: Amount
    transactionCurrency: str = Field(pattern=CURRENCY)
    netValueLC: Amount
    fx: Fx
    confirmedDeliveryDate: Optional[date] = None
    confirmedQty: NonNeg
    revenueRecognitionStage: Literal["BOOKED", "PARTIALLY_DELIVERED", "DELIVERED_NOT_BILLED", "BILLED",
                                     "COMPLETED", "CANCELLED"]
    createdAt: datetime
    profitCentre: Optional[str] = Field(default=None, max_length=10)


class FixedAsset(_Entity):
    assetId: str = Field(max_length=25)
    assetClass: str = Field(max_length=8)
    description: str = Field(max_length=50)
    capitalisationDate: Optional[date] = None
    deactivationDate: Optional[date] = None
    status: Literal["ACTIVE", "UNDER_CONSTRUCTION", "RETIRED"]
    depreciationMethod: Literal["STRAIGHT_LINE", "WRITTEN_DOWN_VALUE", "UNITS_OF_PRODUCTION", "NO_DEPRECIATION"]
    depreciationArea: str = Field(pattern=r"^\d{2}$")
    depreciationKey: str = Field(max_length=4)
    usefulLifeMonths: int = Field(ge=0)
    acquisitionValueLC: Amount
    accumulatedDepreciationLC: NonNegAmount
    netBookValueLC: NonNegAmount
    periodDepreciationLC: NonNegAmount
    fiscalYear: FiscalYearLabel
    fiscalPeriod: Period
    costCentre: Optional[str] = Field(default=None, max_length=10)
    profitCentre: Optional[str] = Field(default=None, max_length=10)
    plant: Optional[Plant] = None


class BankStatementBalances(_Strict):
    openingBalance: Amount
    closingBalance: Amount


class BankTransaction(_Entity):
    bankTransactionId: str = Field(pattern=r"^[A-Z0-9]{2,6}-\d{1,8}-\d{5}$", max_length=30)
    houseBankId: str = Field(max_length=5)
    bankAccountId: str = Field(max_length=11)
    statementNumber: str = Field(pattern=r"^\d{5}$")
    statementDate: date
    accountCurrency: str = Field(pattern=CURRENCY)
    sourceFormat: Literal["MT940", "BAI2", "CAMT053", "MULTICASH", "OTHER"]
    amount: Amount
    direction: Literal["INFLOW", "OUTFLOW"]
    transactionType: Literal["INCOMING_TRANSFER", "OUTGOING_TRANSFER", "CHEQUE", "CASH", "FEE", "INTEREST",
                             "TAX", "OTHER"]
    externalCode: Optional[str] = Field(default=None, max_length=27)
    valueDate: date
    bookingDate: date
    clearingStatus: Literal["OPEN", "POSTED_NOT_CLEARED", "CLEARED"]
    glDocumentId: Optional[str] = Field(default=None, pattern=DOC_ID, max_length=30)
    counterpartyName: Optional[str] = Field(default=None, max_length=140)
    reference: Optional[str] = Field(default=None, max_length=35)
    chequeNumber: Optional[str] = Field(default=None, max_length=13)
    narrative: Optional[str] = Field(default=None, max_length=140)
    statement: BankStatementBalances


class BudgetActual(_Entity):
    budgetActualId: str = Field(max_length=60)
    costCentre: str = Field(max_length=10)
    costElement: str = Field(max_length=10)
    fiscalYear: Optional[FiscalYearLabel] = None
    fiscalPeriod: Period
    isSpecialPeriod: bool
    adjustmentPeriod: Optional[int] = Field(default=None, ge=13, le=16)
    calendarYear: int
    calendarMonth: Period
    planAmountLC: Amount
    actualAmountLC: Amount
    planVersion: str = Field(pattern=r"^\d{3}$")
    varianceLC: Amount
    variancePct: Optional[Decimal] = None


class InventoryPosition(_Entity):
    inventoryPositionId: str = Field(max_length=70)
    materialId: str = Field(max_length=40)
    plant: Plant
    storageLocation: str = Field(max_length=4)
    snapshotDate: date
    unrestrictedQty: NonNeg
    qualityInspectionQty: NonNeg
    blockedQty: NonNeg
    returnsQty: NonNeg
    inTransferQty: NonNeg
    unitValueLC: NonNeg
    stockValueLC: Amount
    baseUnit: str = Field(max_length=3)
    materialType: Literal["RAW", "SEMI_FINISHED", "FINISHED", "OPERATING_SUPPLIES", "OTHER"]


class DomainBatchRequest(_Strict):
    """BatchRequest envelope shared by DST-002 to DST-012. Records are validated per domain."""

    batchId: str = Field(pattern=BATCH_ID)
    sourceSystem: Literal["S4H-MER-PRD", "S4H-MER-QAS", "S4H-MER-DEV"]
    domain: Literal["gl", "ap", "ar", "costcentre", "profitcentre", "matledger", "po", "so", "fixedasset",
                    "bank", "budget", "inventory"]
    extractedAt: Optional[datetime] = None
    recordCount: int = Field(ge=1, le=1000)
    callbackUrl: Optional[str] = None
    records: list[dict] = Field(max_length=1000)


def record_model(field: str, entity: type[BaseModel]) -> type[BaseModel]:
    """RecordEnvelope plus the entity under `field`, for example {"idempotencyKey", "changeType", "payable"}."""
    annotations = {"idempotencyKey": str, "changeType": Literal["UPSERT", "DELETE"], field: entity}
    namespace = {
        "__annotations__": annotations,
        "idempotencyKey": Field(pattern=r"^[a-f0-9]{64}$"),
        "__module__": __name__,
    }
    return type(f"{entity.__name__}Record", (_Strict,), namespace)


@dataclass(frozen=True)
class Endpoint:
    """One FinSight destination: where records of a domain are posted and how FinSight keys them."""

    domain: str
    dst_id: str
    title: str
    resource: str                 # path segment, for example "payables" -> /payables:batch
    record_field: str             # entity field in a record, for example "payable"
    entity: type[BaseModel]
    scope: str
    business_key: Callable[[dict], str]  # business key of an entity dict (unique per tenant and domain)
    put_id_field: Optional[str] = None   # entity field matched by the single-record PUT path, if any

    @property
    def record(self) -> type[BaseModel]:
        return _RECORD_MODELS[self.domain]


def _asset_key(entity: dict) -> str:
    # One record per asset, depreciation area and period, so each period's values stay visible
    return f"{entity['assetId']}|{entity['depreciationArea']}|{entity['fiscalYear']}|{int(entity['fiscalPeriod']):02d}"


ENDPOINTS: dict[str, Endpoint] = {endpoint.domain: endpoint for endpoint in (
    Endpoint("ap", "DST-002", "Payables", "payables", "payable", Payable, "finsight.ap.write",
             lambda e: e["payableId"]),
    Endpoint("ar", "DST-003", "Receivables", "receivables", "receivable", Receivable, "finsight.ar.write",
             lambda e: e["receivableId"]),
    Endpoint("costcentre", "DST-004", "Cost centres", "cost-centres", "costCentre", CostCentre,
             "finsight.masterdata.write", lambda e: e["costCentreId"], put_id_field="costCentreId"),
    Endpoint("profitcentre", "DST-005", "Profit centres", "profit-centres", "profitCentre", ProfitCentre,
             "finsight.masterdata.write", lambda e: e["profitCentreId"], put_id_field="profitCentreId"),
    Endpoint("matledger", "DST-006", "Material valuations", "material-valuations", "materialValuation",
             MaterialValuation, "finsight.inventory.write", lambda e: e["valuationId"]),
    Endpoint("po", "DST-007", "Purchase orders", "purchase-orders", "purchaseOrder", PurchaseOrder,
             "finsight.procurement.write", lambda e: e["purchaseOrderItemId"]),
    Endpoint("so", "DST-008", "Sales orders", "sales-orders", "salesOrder", SalesOrder, "finsight.sales.write",
             lambda e: e["salesOrderItemId"]),
    Endpoint("fixedasset", "DST-009", "Fixed assets", "fixed-assets", "fixedAsset", FixedAsset,
             "finsight.assets.write", _asset_key),
    Endpoint("bank", "DST-010", "Bank transactions", "bank-transactions", "bankTransaction", BankTransaction,
             "finsight.treasury.write", lambda e: e["bankTransactionId"]),
    Endpoint("budget", "DST-011", "Budget vs actual", "budget-actuals", "budgetActual", BudgetActual,
             "finsight.planning.write", lambda e: e["budgetActualId"]),
    Endpoint("inventory", "DST-012", "Inventory positions", "inventory-positions", "inventoryPosition",
             InventoryPosition, "finsight.inventory.write", lambda e: e["inventoryPositionId"]),
)}

_RECORD_MODELS = {domain: record_model(endpoint.record_field, endpoint.entity)
                  for domain, endpoint in ENDPOINTS.items()}

# Every scope the domain loader needs: all write scopes plus reading batch results
ALL_DOMAIN_SCOPES = " ".join(sorted({endpoint.scope for endpoint in ENDPOINTS.values()} | {"finsight.batches.read"}))
