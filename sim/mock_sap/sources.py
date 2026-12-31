"""The SAP sources SRC-002 to SRC-012 served by the mock SAP app, next to the GL source SRC-001.

Each entry ties one OData entity set of api/API_SAP_Source.yaml to its table in fde_sap and its
generator in source_generators.py. The mock app registers one read endpoint per entry.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from sqlalchemy import Table

from sim.mock_sap import models
from sim.mock_sap import source_generators as gen

BASE = "/sap/opu/odata/sap"


@dataclass(frozen=True)
class Source:
    source_id: str                 # SRC-002
    name: str                      # short name used by the CLI and /admin calls, also the topic domain
    title: str
    service: str                   # OData service
    entity_set: str
    key_fields: tuple[str, ...]    # OData key, in the order of the __metadata id
    table: Table
    generate: Callable[[gen.GenContext, list[dict], int], gen.Groups]
    company_field: str = "BUKRS"
    delta: bool = True             # False = full extraction only (no delta token)

    @property
    def path(self) -> str:
        return f"{BASE}/{self.service}/{self.entity_set}"

    @property
    def entity_type(self) -> str:
        return f"{self.service}.{self.entity_set.removeprefix('FactsOf').removeprefix('AttrOf')}Type"

    def entity_key(self, record: dict) -> str:
        """OData key of a record, for example "EBELN='4500000001',EBELP='00010'"."""
        return ",".join(f"{field}='{record[field]}'" for field in self.key_fields)


SOURCES: dict[str, Source] = {source.source_id: source for source in (
    Source("SRC-002", "ap", "Accounts Payable", "ZFI_AP_OPENITEM_ODP_SRV", "FactsOfSupplierOpenItem",
           ("BUKRS", "LIFNR", "GJAHR", "BELNR", "BUZEI"), models.supplier_items_log, gen.supplier_items),
    Source("SRC-003", "ar", "Accounts Receivable", "ZFI_AR_OPENITEM_ODP_SRV", "FactsOfCustomerOpenItem",
           ("BUKRS", "KUNNR", "GJAHR", "BELNR", "BUZEI"), models.customer_items_log, gen.customer_items),
    Source("SRC-004", "costcentre", "Cost Centres", "ZCO_COSTCENTER_ODP_SRV", "AttrOfCostCenter",
           ("KOKRS", "KOSTL", "DATBI"), models.cost_centres_log, gen.cost_centres),
    Source("SRC-005", "profitcentre", "Profit Centres", "ZCO_PROFITCENTER_ODP_SRV", "AttrOfProfitCenter",
           ("KOKRS", "PRCTR", "DATBI"), models.profit_centres_log, gen.profit_centres),
    Source("SRC-006", "matledger", "Material Ledger", "ZCO_MATLEDGER_ODP_SRV", "FactsOfMaterialLedgerValuation",
           ("KALNR", "BDATJ", "POPER", "CURTP"), models.material_ledger_log, gen.material_ledger),
    Source("SRC-007", "po", "Purchase Orders", "ZMM_PURCHASEORDER_ODP_SRV", "FactsOfPurchaseOrderItem",
           ("EBELN", "EBELP"), models.purchase_orders_log, gen.purchase_orders),
    Source("SRC-008", "so", "Sales Orders", "ZSD_SALESORDER_ODP_SRV", "FactsOfSalesOrderItem",
           ("VBELN", "POSNR"), models.sales_orders_log, gen.sales_orders, company_field="BUKRS_VF"),
    Source("SRC-009", "fixedasset", "Fixed Assets", "ZFI_FIXEDASSET_ODP_SRV", "FactsOfFixedAssetValue",
           ("BUKRS", "ANLN1", "ANLN2", "AFABE", "GJAHR", "PERAF"), models.fixed_assets_log, gen.fixed_assets),
    Source("SRC-010", "bank", "Bank Statements", "ZFI_BANKSTATEMENT_ODP_SRV", "FactsOfBankStatementItem",
           ("KUKEY", "ESNUM"), models.bank_statements_log, gen.bank_statements),
    Source("SRC-011", "budget", "Budget vs Actual", "ZCO_BUDGETACTUAL_SRV", "FactsOfCOBudgetActual",
           ("OBJNR", "GJAHR", "PERIO", "WRTTP", "VERSN", "KSTAR"), models.budget_actual, gen.budget_actual,
           delta=False),
    Source("SRC-012", "inventory", "Inventory", "ZMM_INVENTORY_ODP_SRV", "FactsOfMaterialStock",
           ("MATNR", "WERKS", "LGORT"), models.material_stock_log, gen.material_stock),
)}


def find_source(name_or_id: str) -> Source | None:
    """Look up a source by id (SRC-007) or short name (po), case-insensitive."""
    wanted = name_or_id.strip().lower()
    return next((source for source in SOURCES.values()
                 if wanted in (source.source_id.lower(), source.name)), None)
