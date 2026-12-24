"""Postgres-backed message queue that stands in for Kafka in the local simulation.

The services only call these functions, so the production design (Amazon MSK) can replace this
module without changing service logic. Guarantees that match the design:
- at-least-once delivery: a consumer claims rows (NEW -> PROCESSING) and commits them as DONE later;
  rows left in PROCESSING by a crashed consumer go back to NEW (`sweep_stuck`), like uncommitted offsets;
- several consumer processes can run at once: `FOR UPDATE SKIP LOCKED` hands each row to one of them;
- consumers write their output message and mark the input DONE in one transaction, so a crash never
  leaves an output without its input being retried (exactly-once between internal stages).
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

_INSERT = text(
    """
    INSERT INTO message_queue (topic, msg_key, payload, batch_id, correlation_id, status, error_code, error_detail)
    VALUES (:topic, :msg_key, CAST(:payload AS JSONB), :batch_id, :correlation_id, :status, :error_code,
            CAST(:error_detail AS JSONB))
    RETURNING id
    """
)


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
            "error_detail": json.dumps(error_detail, default=str) if error_detail is not None else None,
        },
    )
    return int(result.scalar_one())


async def claim(conn: AsyncConnection, topic: str, limit: int) -> list[dict]:
    """Move up to `limit` NEW messages of a topic to PROCESSING and return them (oldest first).
    Run it in its own short transaction, then process, then `ack`/`release`."""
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
    rows = [dict(r._mapping) for r in result]
    rows.sort(key=lambda r: r["id"])
    return rows


async def ack(conn: AsyncConnection, ids: Iterable[int], result: Any = None, status: str = "DONE") -> None:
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
        {"ids": ids, "status": status, "result": json.dumps(result, default=str) if result is not None else None},
    )


async def ack_each(conn: AsyncConnection, results: dict[int, Any]) -> None:
    for msg_id, res in results.items():
        await ack(conn, [msg_id], res)


async def release(conn: AsyncConnection, ids: Sequence[int]) -> None:
    """Give claimed messages back (pause, circuit open). attempts is not reset."""
    if ids:
        await conn.execute(
            text("UPDATE message_queue SET status = 'NEW', locked_at = NULL WHERE id = ANY(:ids)"),
            {"ids": list(ids)},
        )


async def sweep_stuck(conn: AsyncConnection, older_than_seconds: int) -> int:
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
    result = await conn.execute(
        text("SELECT topic, status, count(*) AS n FROM message_queue GROUP BY topic, status")
    )
    return {(r.topic, r.status): int(r.n) for r in result}


async def pending_for_batch(conn: AsyncConnection, batch_id: str, topics: Sequence[str]) -> int:
    result = await conn.execute(
        text(
            """
            SELECT count(*) FROM message_queue
             WHERE batch_id = :b AND topic = ANY(:topics) AND status IN ('NEW', 'PROCESSING')
            """
        ),
        {"b": batch_id, "topics": list(topics)},
    )
    return int(result.scalar_one())
