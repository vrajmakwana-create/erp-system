"""Helpers to create async SQLAlchemy engines and schemas for the three local PostgreSQL databases."""
from __future__ import annotations

from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def make_engine(url: str, pool_size: int = 5) -> AsyncEngine:
    """Create an async engine. Connections are checked before use so a restarted database is fine."""
    return create_async_engine(url, pool_size=pool_size, max_overflow=10, pool_pre_ping=True)


async def create_schema(url: str, metadata: MetaData, reset: bool = False) -> None:
    """Create all tables of `metadata` that do not exist yet. With reset=True, drop them first."""
    engine = make_engine(url, pool_size=1)
    try:
        async with engine.begin() as conn:
            if reset:
                await conn.run_sync(metadata.drop_all)
            await conn.run_sync(metadata.create_all)
    finally:
        await engine.dispose()


async def truncate_all(engine: AsyncEngine, metadata: MetaData) -> None:
    """Delete every row of every table in `metadata` and restart their id counters."""
    table_names = ", ".join(f'"{table.name}"' for table in metadata.sorted_tables)
    if table_names:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(f"TRUNCATE {table_names} RESTART IDENTITY CASCADE")
