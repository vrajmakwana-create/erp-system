"""Tables of the `fde_finsight` database, used by the mock FinSight app.

The records of all 12 destinations (DST-001 journal entries to DST-012 inventory) share `domain_records`.
"""
from __future__ import annotations

from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, Identity, Index, Integer, MetaData, Numeric, String, Table,
    UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

# One row = one issued OAuth access token with its refresh token.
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

# One row = the stored answer to one batch call, keyed by its Idempotency-Key header (replayed on retry).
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

# One row = one accepted batch with its status, counts and control totals.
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

# One row = the outcome of one record in a batch (created, updated, unchanged or rejected).
record_results = Table(
    "record_results",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("finsight_batch_id", String(40), nullable=False),
    Column("record_index", Integer, nullable=False),
    Column("idempotency_key", String(64), nullable=False),
    Column("business_key", String(80), nullable=False),
    Column("outcome", String(12), nullable=False),
    Column("finsight_record_id", String(40)),
    Column("error_code", String(32)),
    Column("error", JSONB),
    Index("ix_rr_batch", "finsight_batch_id", "record_index"),
)

# One row = the current version of one record stored in FinSight, for all 12 destinations.
# `domain` says which one: gl (journal entry lines, DST-001), ap (payables), ..., inventory (DST-012).
# `business_key` is the domain's key, for example a lineItemId for gl or a payableId for ap.
# `payload` is the record as FinSight accepted it (amounts as exact decimal strings).
domain_records = Table(
    "domain_records",
    metadata,
    Column("finsight_record_id", String(40), primary_key=True),
    Column("tenant_id", String(24), nullable=False),
    Column("domain", String(16), nullable=False),
    Column("business_key", String(80), nullable=False),
    Column("idempotency_key", String(64), nullable=False),
    Column("payload_hash", String(64), nullable=False),
    Column("extraction_batch_id", String(40), nullable=False),
    Column("finsight_batch_id", String(40), nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("version", Integer, nullable=False, server_default="1"),
    UniqueConstraint("tenant_id", "domain", "business_key", name="uq_dr_tenant_domain_key"),
)
# Journal entry lines are read per document (balance check, control totals, delete-document)
Index("ix_dr_tenant_domain_doc", domain_records.c.tenant_id, domain_records.c.domain,
      domain_records.c.payload["documentId"].astext)

# One row = an accepted record idempotency key and its payload hash (a resend with a new payload is rejected).
domain_record_keys = Table(
    "domain_record_keys",
    metadata,
    Column("tenant_id", String(24), primary_key=True),
    Column("domain", String(16), primary_key=True),
    Column("idempotency_key", String(64), primary_key=True),
    Column("payload_hash", String(64), nullable=False),
    Column("business_key", String(80), nullable=False),
)

# Changes create_all cannot make on a database created by an older version of these tables.
# The last one moves journal entries from the old GL-only tables into domain_records, then drops them.
UPGRADES = [
    "ALTER TABLE record_results ALTER COLUMN business_key TYPE varchar(80)",
    """
    DO $$
    BEGIN
      IF to_regclass('journal_entries') IS NOT NULL THEN
        INSERT INTO domain_records (finsight_record_id, tenant_id, domain, business_key, idempotency_key,
                                    payload_hash, extraction_batch_id, finsight_batch_id, payload, version)
        SELECT finsight_record_id, tenant_id, 'gl', line_item_id, idempotency_key, payload_hash,
               extraction_batch_id, finsight_batch_id,
               jsonb_set(payload, '{amountLC}', to_jsonb(amount_lc::text)), version
          FROM journal_entries
        ON CONFLICT DO NOTHING;
        DROP TABLE journal_entries;
      END IF;
      IF to_regclass('record_keys') IS NOT NULL THEN
        INSERT INTO domain_record_keys (tenant_id, domain, idempotency_key, payload_hash, business_key)
        SELECT tenant_id, 'gl', idempotency_key, payload_hash, line_item_id FROM record_keys
        ON CONFLICT DO NOTHING;
        DROP TABLE record_keys;
      END IF;
    END $$
    """,
]
