"""The 11 domains SRC-002..SRC-012 -> DST-002..DST-012 that run through sim/domains (the GL has its own workers).

Each Domain ties together: the SAP OData source (path, key fields, delta or full), the queue topics, the
batch ID prefix, how SAP records are grouped into units (one queue message), the mapping and checks in
mapping.py, and the FinSight endpoint in sim/domain_contracts.py. Values come from api/API_SAP_Source.yaml,
api/API_FinSight_Destination.yaml and mappings/MAP_All_Domains_v1.md.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from datetime import time

from sim.common.time_windows import Schedule
from sim.domain_contracts import ENDPOINTS, Endpoint
from sim.domains import mapping as m
from sim.transformer.dq import Finding

ODATA = "/sap/opu/odata/sap"
DAILY = time(5, 0)  # Tier 3 daily run, IST


def _keys(*fields: str) -> Callable[[dict], str]:
    return lambda record: "|".join(str(record[field]) for field in fields)


@dataclass(frozen=True)
class Domain:
    name: str                 # ap, ar, ... (FinSight `domain` value and topic segment)
    source_id: str            # SRC-002
    prefix: str               # batch ID prefix, for example BATCH-AP-...
    provider: str             # ODP provider (CDS view); also the delta_tokens row
    path: str                 # OData entity set
    key_fields: tuple[str, ...]  # OData key of a source record
    unit_of: Callable[[dict], str]  # records with the same unit travel in one message
    build: Callable[[list[dict], m.Context], list[m.Built]]
    check: Callable[[list[dict], m.Context], list[Finding]]
    schedule: Schedule              # tier and start time (api/API_SAP_Source.yaml `schedule`)
    company_field: str = "BUKRS"
    delta: bool = True        # False: full extraction every run (SRC-011)

    @property
    def endpoint(self) -> Endpoint:
        return ENDPOINTS[self.name]

    @property
    def topic_raw(self) -> str:
        return f"sap.raw.{self.name}.v1"

    @property
    def topic_ready(self) -> str:
        return f"finsight.ready.{self.name}.v1"

    @property
    def topic_dlq(self) -> str:
        return f"dlq.{self.name}.v1"

    @property
    def topic_beq(self) -> str:
        return f"beq.{self.name}.v1"

    def record_key(self, record: dict) -> str:
        return "|".join(str(record[field]) for field in self.key_fields)


DOMAINS: dict[str, Domain] = {domain.name: domain for domain in (
    Domain("ap", "SRC-002", "AP", "ZI_SUPPLIEROPENITEM_ODP",
           f"{ODATA}/ZFI_AP_OPENITEM_ODP_SRV/FactsOfSupplierOpenItem",
           ("BUKRS", "LIFNR", "GJAHR", "BELNR", "BUZEI"), _keys("BUKRS", "GJAHR", "BELNR", "BUZEI"),
           m.build_ap, m.check_ap,
           Schedule(tier=1, offset_minutes=3)),
    Domain("ar", "SRC-003", "AR", "ZI_CUSTOMEROPENITEM_ODP",
           f"{ODATA}/ZFI_AR_OPENITEM_ODP_SRV/FactsOfCustomerOpenItem",
           ("BUKRS", "KUNNR", "GJAHR", "BELNR", "BUZEI"), _keys("BUKRS", "GJAHR", "BELNR", "BUZEI"),
           m.build_ar, m.check_ar,
           Schedule(tier=1, offset_minutes=6)),
    Domain("profitcentre", "SRC-005", "PC", "ZI_PROFITCENTERHIER_ODP",
           f"{ODATA}/ZCO_PROFITCENTER_ODP_SRV/AttrOfProfitCenter",
           ("KOKRS", "PRCTR", "DATBI"), _keys("PRCTR"), m.build_profitcentre, m.check_master,
           Schedule(tier=3, daily_at=DAILY)),
    Domain("costcentre", "SRC-004", "CC", "ZI_COSTCENTERHIER_ODP",
           f"{ODATA}/ZCO_COSTCENTER_ODP_SRV/AttrOfCostCenter",
           ("KOKRS", "KOSTL", "DATBI"), _keys("KOSTL"), m.build_costcentre, m.check_master,
           Schedule(tier=3, daily_at=DAILY, after="profitcentre")),
    Domain("matledger", "SRC-006", "ML", "ZI_MATLEDGERVALUATION_ODP",
           f"{ODATA}/ZCO_MATLEDGER_ODP_SRV/FactsOfMaterialLedgerValuation",
           ("KALNR", "BDATJ", "POPER", "CURTP"), _keys("KALNR", "BDATJ", "POPER"),
           m.build_matledger, m.check_matledger,
           Schedule(tier=2, offset_minutes=12)),
    Domain("po", "SRC-007", "PO", "ZI_PURCHASEORDERITEM_ODP",
           f"{ODATA}/ZMM_PURCHASEORDER_ODP_SRV/FactsOfPurchaseOrderItem",
           ("EBELN", "EBELP"), _keys("EBELN"), m.build_po, m.check_po,
           Schedule(tier=2, offset_minutes=15)),
    Domain("so", "SRC-008", "SO", "ZI_SALESORDERITEM_ODP",
           f"{ODATA}/ZSD_SALESORDER_ODP_SRV/FactsOfSalesOrderItem",
           ("VBELN", "POSNR"), _keys("VBELN"), m.build_so, m.check_so,
           Schedule(tier=2, offset_minutes=18), company_field="BUKRS_VF"),
    Domain("fixedasset", "SRC-009", "FA", "ZI_FIXEDASSETVALUE_ODP",
           f"{ODATA}/ZFI_FIXEDASSET_ODP_SRV/FactsOfFixedAssetValue",
           ("BUKRS", "ANLN1", "ANLN2", "AFABE", "GJAHR", "PERAF"), _keys("BUKRS", "ANLN1", "GJAHR", "PERAF"),
           m.build_fixedasset, m.check_fixedasset,
           Schedule(tier=3, daily_at=DAILY, after="costcentre")),
    Domain("bank", "SRC-010", "BNK", "Z_C_BANKSTATEMENTITEM",
           f"{ODATA}/ZFI_BANKSTATEMENT_ODP_SRV/FactsOfBankStatementItem",
           ("KUKEY", "ESNUM"), _keys("KUKEY"), m.build_bank, m.check_bank,
           Schedule(tier=1, offset_minutes=9)),
    Domain("budget", "SRC-011", "BUD", "Z_C_COBUDGETACTUAL",
           f"{ODATA}/ZCO_BUDGETACTUAL_SRV/FactsOfCOBudgetActual",
           ("OBJNR", "GJAHR", "PERIO", "WRTTP", "VERSN", "KSTAR"), _keys("OBJNR", "GJAHR", "PERIO", "VERSN", "KSTAR"),
           m.build_budget, m.check_budget,
           Schedule(tier=3, daily_at=DAILY, after="fixedasset"), delta=False),
    Domain("inventory", "SRC-012", "INV", "ZI_MATERIALSTOCK_ODP",
           f"{ODATA}/ZMM_INVENTORY_ODP_SRV/FactsOfMaterialStock",
           ("MATNR", "WERKS", "LGORT"), _keys("MATNR", "WERKS", "LGORT"), m.build_inventory, m.check_inventory,
           Schedule(tier=2, offset_minutes=21)),
)}


def find_domain(name_or_id: str) -> Domain | None:
    """Look up a domain by name (po) or source id (SRC-007), case-insensitive."""
    wanted = name_or_id.strip().lower()
    return next((domain for domain in DOMAINS.values() if wanted in (domain.name, domain.source_id.lower())), None)
