"""Postgres-backed message queue that stands in for Kafka in the local simulation.

The services only use the functions in this module, so in production (Amazon MSK) this module can
be replaced without changing the service logic. It behaves like Kafka in the ways that matter here:
- At-least-once delivery: a consumer claims rows (NEW -> PROCESSING) and marks them DONE later.
  Rows left in PROCESSING by a crashed consumer go back to NEW (`sweep_stuck`), like uncommitted
  offsets.
- Several consumer processes can run at once: `FOR UPDATE SKIP LOCKED` gives each row to only one.
- A consumer writes its output message and marks its input DONE in the same transaction, so a crash
  never leaves an output behind while the input is retried (exactly-once between internal stages).
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

_INSERT = text(
    """
    INSERT INTO message_queue
           (topic, msg_key, payload, batch_id, correlation_id, status, error_code, error_detail)
    VALUES (:topic, :msg_key, CAST(:payload AS JSONB), :batch_id, :correlation_id, :status, :error_code,
            CAST(:error_detail AS JSONB))
    RETURNING id
    """
)


def _to_json_or_none(value: Any) -> str | None:
    """Serialize `value` to JSON text, keeping None as SQL NULL."""
    return json.dumps(value, default=str) if value is not None else None


async def publish(
    conn: AsyncConnection,
    topic: str,
    key: str,
    payload: dict,
    batch_id: str,
    correlation_id: str,
    *,
    status: str = "NEW",
    error_code: str | None = None,
    error_detail: Any = None,
) -> int:
    """Insert one message and return its id. `key` is stored as msg_key."""
    result = await conn.execute(
        _INSERT,
        {
            "topic": topic,
            "msg_key": key,
            "payload": json.dumps(payload, default=str),
            "batch_id": batch_id,
            "correlation_id": correlation_id,
            "status": status,
            "error_code": error_code,
            "error_detail": _to_json_or_none(error_detail),
        },
    )
    return int(result.scalar_one())


async def claim(conn: AsyncConnection, topic: str, limit: int) -> list[dict]:
    """Move up to `limit` NEW messages of a topic to PROCESSING and return them, oldest first.

    Run it in its own short transaction, then process the messages, then call `ack` or `release`.
    """
    result = await conn.execute(
        text(
            """
            UPDATE message_queue
               SET status = 'PROCESSING', locked_at = now(), attempts = attempts + 1
             WHERE id IN (
                   SELECT id FROM message_queue
                    WHERE topic = :topic AND status = 'NEW'
                    ORDER BY id
                    LIMIT :limit
                    FOR UPDATE SKIP LOCKED)
         RETURNING id, topic, msg_key, payload, batch_id, correlation_id, attempts
            """
        ),
        {"topic": topic, "limit": limit},
    )
    messages = [dict(row._mapping) for row in result]
    # UPDATE ... RETURNING does not keep the subquery's order
    messages.sort(key=lambda message: message["id"])
    return messages


async def ack(conn: AsyncConnection, ids: Iterable[int], result: Any = None, status: str = "DONE") -> None:
    """Mark messages as finished (DONE by default). `result`, if given, is stored on each message."""
    ids = list(ids)
    if not ids:
        return
    await conn.execute(
        text(
            """
            UPDATE message_queue
               SET status = :status, done_at = now(), locked_at = NULL,
                   result = COALESCE(CAST(:result AS JSONB), result)
             WHERE id = ANY(:ids)
            """
        ),
        {"ids": ids, "status": status, "result": _to_json_or_none(result)},
    )


async def ack_each(conn: AsyncConnection, results: dict[int, Any]) -> None:
    """Mark each message DONE with its own result ({message id: result})."""
    for message_id, message_result in results.items():
        await ack(conn, [message_id], message_result)


async def release(conn: AsyncConnection, ids: Sequence[int]) -> None:
    """Give claimed messages back (pause, circuit open). attempts is not reset."""
    if ids:
        await conn.execute(
            text("UPDATE message_queue SET status = 'NEW', locked_at = NULL WHERE id = ANY(:ids)"),
            {"ids": list(ids)},
        )


async def sweep_stuck(conn: AsyncConnection, older_than_seconds: int) -> int:
    """Put PROCESSING messages locked longer than `older_than_seconds` back to NEW.

    Returns how many messages were reset.
    """
    result = await conn.execute(
        text(
            """
            UPDATE message_queue SET status = 'NEW', locked_at = NULL
             WHERE status = 'PROCESSING' AND locked_at < now() - make_interval(secs => :secs)
            """
        ),
        {"secs": older_than_seconds},
    )
    return result.rowcount or 0


async def depth(conn: AsyncConnection) -> dict[tuple[str, str], int]:
    """Count messages per (topic, status)."""
    result = await conn.execute(
        text(
            "SELECT topic, status, count(*) AS message_count FROM message_queue GROUP BY topic, status"
        )
    )
    return {(row.topic, row.status): int(row.message_count) for row in result}


async def pending_for_batch(conn: AsyncConnection, batch_id: str, topics: Sequence[str]) -> int:
    """Count messages of a batch on `topics` that are still NEW or PROCESSING."""
    result = await conn.execute(
        text(
            """
            SELECT count(*) FROM message_queue
             WHERE batch_id = :batch_id AND topic = ANY(:topics) AND status IN ('NEW', 'PROCESSING')
            """
        ),
        {"batch_id": batch_id, "topics": list(topics)},
    )
    return int(result.scalar_one())
