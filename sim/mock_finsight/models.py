"""Tables of the `finsight_mock` database."""
from __future__ import annotations

from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, Identity, Index, Integer, MetaData, Numeric, String, Table,
    UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

oauth_tokens = Table(
    "oauth_tokens",
    metadata,
    Column("access_token", String(64), primary_key=True),
    Column("refresh_token", String(64), unique=True),
    Column("client_id", String(64), nullable=False),
    Column("scopes", String(400), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("refresh_expires_at", DateTime(timezone=True), nullable=False),
    Column("revoked", Boolean, nullable=False, server_default="false"),
)

# Batch-level idempotency (Idempotency-Key header, kept 72 h by FinSight)
batch_requests = Table(
    "batch_requests",
    metadata,
    Column("tenant_id", String(24), primary_key=True),
    Column("idempotency_key", String(64), primary_key=True),
    Column("request_hash", String(64), nullable=False),
    Column("status_code", Integer, nullable=False),
    Column("response", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

finsight_batches = Table(
    "finsight_batches",
    metadata,
    Column("finsight_batch_id", String(40), primary_key=True),
    Column("tenant_id", String(24), nullable=False),
    Column("batch_id", String(40), nullable=False),
    Column("domain", String(16), nullable=False),
    Column("status", String(24), nullable=False),
    Column("counts", JSONB, nullable=False),
    Column("control_totals", JSONB, nullable=False),
    Column("received_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("completed_at", DateTime(timezone=True)),
    UniqueConstraint("tenant_id", "batch_id", name="uq_fs_batch_tenant_batch"),
)

record_results = Table(
    "record_results",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("finsight_batch_id", String(40), nullable=False),
    Column("record_index", Integer, nullable=False),
    Column("idempotency_key", String(64), nullable=False),
    Column("business_key", String(40), nullable=False),
    Column("outcome", String(12), nullable=False),
    Column("finsight_record_id", String(40)),
    Column("error_code", String(32)),
    Column("error", JSONB),
    Index("ix_rr_batch", "finsight_batch_id", "record_index"),
)

# Every record idempotency key ever accepted, with the payload hash (DQ-030 / ERR-LOAD-004)
record_keys = Table(
    "record_keys",
    metadata,
    Column("tenant_id", String(24), primary_key=True),
    Column("idempotency_key", String(64), primary_key=True),
    Column("payload_hash", String(64), nullable=False),
    Column("line_item_id", String(40), nullable=False),
)

journal_entries = Table(
    "journal_entries",
    metadata,
    Column("finsight_record_id", String(40), primary_key=True),
    Column("tenant_id", String(24), nullable=False),
    Column("line_item_id", String(40), nullable=False),
    Column("document_id", String(30), nullable=False),
    Column("idempotency_key", String(64), nullable=False),
    Column("payload_hash", String(64), nullable=False),
    Column("debit_credit", String(6), nullable=False),
    Column("amount_lc", Numeric(17, 2), nullable=False),
    Column("posting_date", String(10), nullable=False),
    Column("extraction_batch_id", String(40), nullable=False),
    Column("finsight_batch_id", String(40), nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("version", Integer, nullable=False, server_default="1"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("tenant_id", "line_item_id", name="uq_je_tenant_line"),
    Index("ix_je_tenant_doc", "tenant_id", "document_id"),
)
