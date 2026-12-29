"""Fixtures for the simulation tests.

The tests use their own databases (fde_sap_test, fde_finsight_test, fde_integration_test) on the local
PostgreSQL from .env: `_test` is appended to the database URLs found there, and missing databases are
created on first run. Both mock apps run in-process on ports 18001/18002.
Retry waits are scaled by TIME_SCALE=0.001, so a 60 s wait takes 60 ms.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# The environment must be set before any sim module reads the settings, hence the late imports below.
_env = {**dotenv_values(ROOT / ".env"), **os.environ}
for name in ("SAP_DB_URL", "FINSIGHT_DB_URL", "INTEGRATION_DB_URL"):
    url = _env.get(name)
    if not url:
        pytest.exit(f"{name} missing: create .env from .env.example first", returncode=2)
    if not urlparse(url).path.endswith("_test"):
        url = url + "_test"
    os.environ[name] = url
os.environ.update({
    "SAP_BASE_URL": "http://127.0.0.1:18001",
    "FINSIGHT_BASE_URL": "http://127.0.0.1:18002",
    "TIME_SCALE": "0.001",
    "EXTRACT_INTERVAL_MINUTES": "0",
    "EXTRACT_SCHEDULE": "false",  # tests run sources at any time; schedule tests switch it on themselves
    "REPORTS_DIR": tempfile.mkdtemp(prefix="sim-recon-"),
    "ENVIRONMENT": "DEV",
})

import asyncpg  # noqa: E402
import httpx  # noqa: E402
import uvicorn  # noqa: E402

from sim.common.config import get_settings  # noqa: E402
from sim.common.db import create_schema, make_engine, truncate_all  # noqa: E402
from sim.common.models import metadata as integration_md  # noqa: E402
from sim.mock_finsight.models import metadata as finsight_md  # noqa: E402
from sim.mock_sap.models import metadata as sap_md  # noqa: E402


async def _ensure_databases() -> None:
    """Create the three test databases if needed, then drop and re-create their tables."""
    settings = get_settings()
    for url in (settings.sap_db_url, settings.finsight_db_url, settings.integration_db_url):
        parsed = urlparse(url.replace("postgresql+asyncpg", "postgresql"))
        conn = await asyncpg.connect(user=parsed.username, password=parsed.password, host=parsed.hostname,
                                     port=parsed.port or 5432, database="postgres")
        try:
            database = parsed.path.lstrip("/")
            if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", database):
                await conn.execute(f'CREATE DATABASE "{database}"')
        finally:
            await conn.close()
    await create_schema(settings.sap_db_url, sap_md, reset=True)
    await create_schema(settings.finsight_db_url, finsight_md, reset=True)
    await create_schema(settings.integration_db_url, integration_md, reset=True)


class _Server(threading.Thread):
    """A uvicorn server running one mock app in a background thread."""

    def __init__(self, app_path: str, port: int) -> None:
        super().__init__(daemon=True)
        config = uvicorn.Config(app_path, host="127.0.0.1", port=port, log_level="warning")
        self.server = uvicorn.Server(config)

    def run(self) -> None:
        self.server.run()


@pytest.fixture(scope="session", autouse=True)
def mock_servers():
    """Prepare the databases and run both mocks for the whole test session."""
    asyncio.run(_ensure_databases())
    servers = [_Server("sim.mock_sap.app:app", 18001), _Server("sim.mock_finsight.app:app", 18002)]
    for server in servers:
        server.start()
    deadline = time.time() + 20
    while not all(server.server.started for server in servers):
        if time.time() > deadline:
            pytest.exit("mock servers did not start", returncode=2)
        time.sleep(0.1)
    yield
    for server in servers:
        server.server.should_exit = True
    for server in servers:
        server.join(timeout=10)


@pytest.fixture
async def clean():
    """Reset both mocks and empty the integration tables before a test."""
    settings = get_settings()
    async with httpx.AsyncClient(timeout=30) as client:
        for base in (settings.sap_base_url, settings.finsight_base_url):
            (await client.post(f"{base}/admin/reset")).raise_for_status()
    db = make_engine(settings.integration_db_url, 1)
    await truncate_all(db, integration_md)
    await db.dispose()
    yield
