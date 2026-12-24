"""Async SQLAlchemy engines for the three local PostgreSQL databases."""
from __future__ import annotations

from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def make_engine(url: str, pool_size: int = 5) -> AsyncEngine:
    return create_async_engine(url, pool_size=pool_size, max_overflow=10, pool_pre_ping=True)


async def create_schema(url: str, metadata: MetaData, reset: bool = False) -> None:
    engine = make_engine(url, pool_size=1)
    try:
        async with engine.begin() as conn:
            if reset:
                await conn.run_sync(metadata.drop_all)
            await conn.run_sync(metadata.create_all)
    finally:
        await engine.dispose()


async def truncate_all(engine: AsyncEngine, metadata: MetaData) -> None:
    names = ", ".join(f'"{t.name}"' for t in metadata.sorted_tables)
    if names:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(f"TRUNCATE {names} RESTART IDENTITY CASCADE")
