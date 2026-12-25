"""Tables of the `sap_mock` database.

`acdoca_log` is append-only, like the ODP delta queue (ODQ): every new or changed journal entry line
is a new row with a higher `change_seq`. The current state of a line is its row with the highest
change_seq. A delta request returns the rows with change_seq in (last token, new token].
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Column, DateTime, Identity, Index, Integer, MetaData, Sequence, String, Table, func
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

change_seq = Sequence("acdoca_change_seq", metadata=metadata, start=1)

acdoca_log = Table(
    "acdoca_log",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("change_seq", BigInteger, nullable=False),
    Column("rbukrs", String(4), nullable=False),
    Column("gjahr", String(4), nullable=False),
    Column("belnr", String(10), nullable=False),
    Column("docln", String(6), nullable=False), 
    Column("data", JSONB, nullable=False),  # all CDS fields with SAP names and formats
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Index("ix_acdoca_seq", "change_seq"),
    Index("ix_acdoca_doc", "rbukrs", "gjahr", "belnr"),
)

# Document number ranges per company code and fiscal year (FBN1, range 01)
number_ranges = Table(
    "number_ranges",
    metadata,
    Column("rbukrs", String(4), primary_key=True),
    Column("gjahr", String(4), primary_key=True),
    Column("next_number", Integer, nullable=False),
)
