"""Test helper: drives the real workers in-process against the in-process mocks."""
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
    def __init__(self, **overrides) -> None:
        s = get_settings()
        if overrides:
            s = s.model_copy(update=overrides)
        self.settings = s
        self.logs = io.StringIO()
        self.rt = Runtime("sap-extraction-agent", settings=s, log=JsonLogger("sap-extraction-agent", self.logs))
        self.sap = SapClient(self.rt)
        self.fs = FinSightClient(self.rt)
        self.rsap, self.rfs = make_clients(self.rt)
        self.admin_sap = httpx.AsyncClient(base_url=s.sap_base_url, timeout=60)
        self.admin_fs = httpx.AsyncClient(base_url=s.finsight_base_url, timeout=60)
        self.fs_db = make_engine(s.finsight_db_url, 2)

    async def close(self) -> None:
        for c in (self.sap, self.fs):
            await c.close()
        for c in (self.rsap, self.rfs, self.admin_sap, self.admin_fs):
            await c.aclose()
        await self.fs_db.dispose()
        await self.rt.close()

    # ---- driving the pipeline
    async def generate(self, **body) -> dict:
        r = await self.admin_sap.post("/admin/generate", json=body)
        r.raise_for_status()
        return r.json()

    async def extract(self, now=None) -> dict:
        return await extract(self.rt, self.sap, now=now)

    async def transform(self) -> int:
        return await transform_drain(self.rt)

    async def load(self) -> int:
        return await load_drain(self.rt, self.fs)

    async def reconcile(self) -> int:
        return await reconcile(self.rt, self.rsap, self.rfs)

    async def cycle(self) -> dict:
        res = await self.extract()
        await self.transform()
        await self.load()
        await self.reconcile()
        return res

    # ---- inspection
    async def batch(self, batch_id: str) -> dict:
        """The batch_runs row plus the reconciliation report the reconciler wrote to disk (if any)."""
        async with self.rt.engine.connect() as conn:
            query = select(batch_runs).where(batch_runs.c.batch_id == batch_id)
            batch = dict((await conn.execute(query)).mappings().one())
        report_file = Path(self.settings.reports_dir) / f"{batch_id}.json"
        batch["report"] = json.loads(report_file.read_text(encoding="utf-8")) if report_file.exists() else None
        return batch

    async def token(self) -> dict:
        async with self.rt.engine.connect() as conn:
            row = (await conn.execute(select(delta_tokens))).mappings().first()
            return dict(row) if row else {}

    async def queue(self, topic: str, status: str | None = None) -> list[dict]:
        q = "SELECT * FROM message_queue WHERE topic = :t" + (" AND status = :s" if status else "") + " ORDER BY id"
        async with self.rt.engine.connect() as conn:
            return [dict(r) for r in (await conn.execute(text(q), {"t": topic, "s": status})).mappings()]

    async def fs_lines(self) -> list[dict]:
        async with self.fs_db.connect() as conn:
            return [dict(r) for r in (await conn.execute(text("SELECT * FROM journal_entries ORDER BY line_item_id"))).mappings()]

    async def sap_stats(self) -> dict:
        return (await self.admin_sap.get("/admin/stats")).json()

    async def sap_fault(self, **body) -> None:
        (await self.admin_sap.post("/admin/faults", json=body)).raise_for_status()

    async def fs_fault(self, **body) -> None:
        (await self.admin_fs.post("/admin/faults", json=body)).raise_for_status()

    def log_records(self) -> list[dict]:
        return [json.loads(line) for line in self.logs.getvalue().splitlines() if line.strip()]
