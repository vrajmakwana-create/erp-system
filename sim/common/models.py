"""Tables of the `fde_integration` database: the integration's own control data (delta tokens, batches,
load audit) plus the Postgres-backed queue that stands in for Kafka in the local simulation."""
from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Identity,
    Index,
    Integer,
    MetaData,
    Sequence,
    String,
    Table,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

# One row is one queue message (the Kafka stand-in). `topic` holds the Kafka topic name.
# status: NEW -> PROCESSING -> DONE, or PARKED (DLQ / business exception queue), REPLAYED, FAILED.
message_queue = Table(
    "message_queue",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("topic", String(64), nullable=False),
    Column("msg_key", String(80), nullable=False),  # {companyCode}|{documentKey}, like a Kafka key
    Column("payload", JSONB, nullable=False),
    Column("batch_id", String(40), nullable=False),
    Column("correlation_id", String(36), nullable=False),
    Column("status", String(12), nullable=False, server_default="NEW"),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("error_code", String(16)),
    Column("error_detail", JSONB),
    Column("result", JSONB),
    Column("locked_at", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("done_at", DateTime(timezone=True)),
    Index("ix_mq_topic_status_id", "topic", "status", "id"),
    Index("ix_mq_batch_topic", "batch_id", "topic"),
)

# One row per SAP ODP provider: where the next delta extraction starts.
# committed_token only moves forward after the batch that used pending_token has reconciled.
delta_tokens = Table(
    "delta_tokens",
    metadata,
    Column("provider", String(40), primary_key=True),
    Column("committed_token", String(40)),
    Column("pending_token", String(40)),
    Column("pending_batch_id", String(40)),
    Column("last_run_at", DateTime(timezone=True)),
)

# One row per extraction batch, from extraction until reconciliation.
# status: EXTRACTED -> RECONCILED | RECONCILED_WITH_EXCEPTIONS | BREAK; REPLAYING after a DLQ replay.
batch_runs = Table(
    "batch_runs",
    metadata,
    Column("batch_id", String(40), primary_key=True),
    Column("domain", String(16), nullable=False),
    Column("provider", String(40), nullable=False),
    Column("correlation_id", String(36), nullable=False),
    Column("status", String(32), nullable=False),
    Column("from_token", String(40)),
    Column("to_token", String(40), nullable=False),
    Column("docs_extracted", Integer, nullable=False),
    Column("lines_extracted", Integer, nullable=False),
    Column("extract_started_at", DateTime(timezone=True), nullable=False),
    Column("extract_finished_at", DateTime(timezone=True), nullable=False),
    Column("reconciled_at", DateTime(timezone=True)),
)

# One row per batch call the loader made to FinSight: an audit of what was sent to which tenant
# and how it ended.
load_calls = Table(
    "load_calls",
    metadata,
    Column("id", BigInteger, Identity(), primary_key=True),
    Column("loader_batch_id", String(40), nullable=False),
    Column("tenant_id", String(24), nullable=False),
    Column("finsight_batch_id", String(40)),
    Column("record_count", Integer, nullable=False),
    Column("outcome", String(16), nullable=False),  # OK / DLQ / PAUSED
    Column("error_code", String(16)),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)

# Counters for the numeric suffix of extraction and loader batch ids
loader_batch_seq = Sequence("loader_batch_seq", metadata=metadata, start=1)
extract_batch_seq = Sequence("extract_batch_seq", metadata=metadata, start=1)
