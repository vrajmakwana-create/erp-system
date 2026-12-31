"""Test helper that runs the real pipeline workers in this process against the in-process mocks.

Each test creates a Pipeline, calls generate() to post SAP documents, drives the stages
(extract, transform, load, reconcile or cycle for all four) and then inspects the databases,
queues and captured JSON logs.
"""
from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
from sqlalchemy import select, text

from sim.common.config import get_settings
from sim.common.db import make_engine
from sim.common.logs import JsonLogger
from sim.common.models import batch_runs, delta_tokens
from sim.common.runtime import Runtime
from sim.extractor.worker import SapClient, run_once as extract
from sim.loader.client import FinSightClient
from sim.loader.worker import drain as load_drain
from sim.reconciler.worker import make_clients, run_once as reconcile
from sim.transformer.worker import drain as transform_drain


class Pipeline:
    """All pipeline stages sharing one runtime, plus admin clients for the two mocks.

    Keyword arguments override settings fields, e.g. Pipeline(sap_package_size=5).
    """

    def __init__(self, **overrides) -> None:
        settings = get_settings()
        if overrides:
            settings = settings.model_copy(update=overrides)
        self.settings = settings
        self.logs = io.StringIO()
        logger = JsonLogger("sap-extraction-agent", self.logs)
        self.runtime = Runtime("sap-extraction-agent", settings=settings, log=logger)
        self.sap = SapClient(self.runtime)
        self.finsight = FinSightClient(self.runtime)
        self.recon_sap, self.recon_finsight = make_clients(self.runtime)
        self.admin_sap = httpx.AsyncClient(base_url=settings.sap_base_url, timeout=60)
        self.admin_fs = httpx.AsyncClient(base_url=settings.finsight_base_url, timeout=60)
        self.finsight_db = make_engine(settings.finsight_db_url, 2)

    async def close(self) -> None:
        for client in (self.sap, self.finsight):
            await client.close()
        for client in (self.recon_sap, self.recon_finsight, self.admin_sap, self.admin_fs):
            await client.aclose()
        await self.finsight_db.dispose()
        await self.runtime.close()

    # Driving the pipeline

    async def generate(self, **body) -> dict:
        response = await self.admin_sap.post("/admin/generate", json=body)
        response.raise_for_status()
        return response.json()

    async def extract(self, now=None) -> dict:
        return await extract(self.runtime, self.sap, now=now)

    async def transform(self) -> int:
        return await transform_drain(self.runtime)

    async def load(self) -> int:
        return await load_drain(self.runtime, self.finsight)

    async def reconcile(self) -> int:
        return await reconcile(self.runtime, self.recon_sap, self.recon_finsight)

    async def cycle(self) -> dict:
        """Run all four stages once and return the extraction result."""
        result = await self.extract()
        await self.transform()
        await self.load()
        await self.reconcile()
        return result

    # Inspection

    async def batch(self, batch_id: str) -> dict:
        """The batch_runs row plus the reconciliation report the reconciler wrote to disk (if any)."""
        async with self.runtime.engine.connect() as conn:
            query = select(batch_runs).where(batch_runs.c.batch_id == batch_id)
            batch = dict((await conn.execute(query)).mappings().one())
        report_file = Path(self.settings.reports_dir) / f"{batch_id}.json"
        if report_file.exists():
            batch["report"] = json.loads(report_file.read_text(encoding="utf-8"))
        else:
            batch["report"] = None
        return batch

    async def token(self) -> dict:
        async with self.runtime.engine.connect() as conn:
            row = (await conn.execute(select(delta_tokens))).mappings().first()
            return dict(row) if row else {}

    async def queue(self, topic: str, status: str | None = None) -> list[dict]:
        query = "SELECT * FROM message_queue WHERE topic = :t"
        if status:
            query += " AND status = :s"
        query += " ORDER BY id"
        async with self.runtime.engine.connect() as conn:
            result = await conn.execute(text(query), {"t": topic, "s": status})
            return [dict(row) for row in result.mappings()]

    async def fs_lines(self) -> list[dict]:
        """Journal entry lines stored in FinSight (domain 'gl' of domain_records), one dict per line."""
        query = text(
            """
            SELECT finsight_record_id, tenant_id, business_key AS line_item_id,
                   payload->>'documentId' AS document_id, payload->>'debitCreditIndicator' AS debit_credit,
                   (payload->>'amountLC')::numeric(17, 2) AS amount_lc, payload->>'postingDate' AS posting_date,
                   idempotency_key, payload_hash, extraction_batch_id, finsight_batch_id, payload, version
              FROM domain_records WHERE domain = 'gl' ORDER BY business_key
            """)
        async with self.finsight_db.connect() as conn:
            return [dict(row) for row in (await conn.execute(query)).mappings()]

    async def sap_stats(self) -> dict:
        return (await self.admin_sap.get("/admin/stats")).json()

    async def sap_fault(self, **body) -> None:
        (await self.admin_sap.post("/admin/faults", json=body)).raise_for_status()

    async def fs_fault(self, **body) -> None:
        (await self.admin_fs.post("/admin/faults", json=body)).raise_for_status()

    def log_records(self) -> list[dict]:
        return [json.loads(line) for line in self.logs.getvalue().splitlines() if line.strip()]
