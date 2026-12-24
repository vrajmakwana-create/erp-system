"""Fixtures for the simulation tests.

The tests use their own databases (sap_mock_test, finsight_mock_test, integration_test) on the local
PostgreSQL from .env, created on first run, and start both mock apps in-process on ports 18001/18002.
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
    s = get_settings()
    for url in (s.sap_db_url, s.finsight_db_url, s.integration_db_url):
        u = urlparse(url.replace("postgresql+asyncpg", "postgresql"))
        conn = await asyncpg.connect(user=u.username, password=u.password, host=u.hostname, port=u.port or 5432,
                                     database="postgres")
        try:
            name = u.path.lstrip("/")
            if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
                await conn.execute(f'CREATE DATABASE "{name}"')
        finally:
            await conn.close()
    await create_schema(s.sap_db_url, sap_md, reset=True)
    await create_schema(s.finsight_db_url, finsight_md, reset=True)
    await create_schema(s.integration_db_url, integration_md, reset=True)


class _Server(threading.Thread):
    def __init__(self, app_path: str, port: int) -> None:
        super().__init__(daemon=True)
        self.server = uvicorn.Server(uvicorn.Config(app_path, host="127.0.0.1", port=port, log_level="warning"))

    def run(self) -> None:
        self.server.run()


@pytest.fixture(scope="session", autouse=True)
def mock_servers():
    asyncio.run(_ensure_databases())
    servers = [_Server("sim.mock_sap.app:app", 18001), _Server("sim.mock_finsight.app:app", 18002)]
    for srv in servers:
        srv.start()
    deadline = time.time() + 20
    while not all(s.server.started for s in servers):
        if time.time() > deadline:
            pytest.exit("mock servers did not start", returncode=2)
        time.sleep(0.1)
    yield
    for srv in servers:
        srv.server.should_exit = True
    for srv in servers:
        srv.join(timeout=10)


@pytest.fixture
async def clean():
    s = get_settings()
    async with httpx.AsyncClient(timeout=30) as c:
        for base in (s.sap_base_url, s.finsight_base_url):
            (await c.post(f"{base}/admin/reset")).raise_for_status()
    eng = make_engine(s.integration_db_url, 1)
    await truncate_all(eng, integration_md)
    await eng.dispose()
    yield
