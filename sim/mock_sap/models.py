"""Tables of the `fde_sap` database, used by the mock SAP app.

`acdoca_log` (SRC-001 GL) is append-only, like SAP's delta queue: every new or changed journal entry line
is stored as a new row with a higher `change_seq`. The current state of a line is its row with the
highest change_seq. A delta request returns the rows with change_seq in (last token, new token].
The other sources (SRC-002 to SRC-012) follow the same pattern with one `<sap table>_log` table each,
except SRC-011, a full extraction, whose `cosp_coss` table holds only current values.
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Column, Identity, Index, Integer, MetaData, Sequence, String, Table
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

change_seq = Sequence("acdoca_change_seq", metadata=metadata, start=1)

# One row = one version of one journal entry line (SAP table ACDOCA).
acdoca_log = Table(
    "acdoca_log",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("change_seq", BigInteger, nullable=False),
    Column("rbukrs", String(4), nullable=False),
    Column("gjahr", String(4), nullable=False),
    Column("belnr", String(10), nullable=False),
    Column("docln", String(6), nullable=False),
    Column("data", JSONB, nullable=False),  # all line fields with SAP names and formats
    Index("ix_acdoca_seq", "change_seq"),
    Index("ix_acdoca_doc", "rbukrs", "gjahr", "belnr"),
)

# One row = the next free document number for a company code and fiscal year.
number_ranges = Table(
    "number_ranges",
    metadata,
    Column("rbukrs", String(4), primary_key=True),
    Column("gjahr", String(4), primary_key=True),
    Column("next_number", Integer, nullable=False),
)


def _delta_log(name: str) -> Table:
    """Append-only delta queue table for one ODP source (SRC-002 to SRC-012, except SRC-011).

    Works like acdoca_log: every new or changed record is a new row with a higher change_seq from the
    table's own sequence `<name>_change_seq`. `entity_key` is the OData key, for example
    "EBELN='4500000001',EBELP='00010'". `data` holds the record with SAP field names and formats.
    """
    Sequence(f"{name}_change_seq", metadata=metadata, start=1)
    return Table(
        name,
        metadata,
        Column("id", BigInteger, Identity(), primary_key=True),
        Column("change_seq", BigInteger, nullable=False),
        Column("entity_key", String(200), nullable=False),
        Column("bukrs", String(4), nullable=False),
        Column("data", JSONB, nullable=False),
        Index(f"ix_{name}_seq", "change_seq"),
        Index(f"ix_{name}_key", "entity_key"),
    )


# Table names follow the main SAP table behind each CDS view (see api/API_SAP_Source.yaml).
supplier_items_log = _delta_log("bsik_bsak_log")     # SRC-002 AP items (BSIK open, BSAK cleared) + LFA1
customer_items_log = _delta_log("bsid_bsad_log")     # SRC-003 AR items (BSID open, BSAD cleared) + KNA1
cost_centres_log = _delta_log("csks_log")            # SRC-004 cost centres (CSKS, CSKT, hierarchy)
profit_centres_log = _delta_log("cepc_log")          # SRC-005 profit centres (CEPC, CEPCT, hierarchy)
material_ledger_log = _delta_log("ckmlcr_log")       # SRC-006 material ledger valuation (CKMLCR, MBEW)
purchase_orders_log = _delta_log("ekpo_log")         # SRC-007 purchase order items (EKKO, EKPO, EKET)
sales_orders_log = _delta_log("vbap_log")            # SRC-008 sales order items (VBAK, VBAP, VBEP)
fixed_assets_log = _delta_log("anlp_log")            # SRC-009 asset values per period (ANLA, ANLZ, ANLP)
bank_statements_log = _delta_log("febep_log")        # SRC-010 bank statement lines (FEBKO, FEBEP)
material_stock_log = _delta_log("mard_log")          # SRC-012 stock per storage location (MARD, MBEW)

# SRC-011 is a full extraction without a delta queue, so this table holds only the current totals:
# one row per cost centre, fiscal year, period, value type (plan/actual), version and cost element.
budget_actual = Table(
    "cosp_coss",
    metadata,
    Column("entity_key", String(200), primary_key=True),
    Column("bukrs", String(4), nullable=False),
    Column("data", JSONB, nullable=False),
)
