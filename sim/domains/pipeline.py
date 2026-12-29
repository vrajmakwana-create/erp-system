"""Runs the four stages (extract, transform, load, reconcile) for the domains SRC-002..SRC-012.

`cycle` does one pass over the domains in tier order (Tier 1 first); `python -m sim.domains` repeats it (the extractor still respects
the ODP interval per provider). The GL keeps its own four workers in sim/extractor, sim/transformer,
sim/loader and sim/reconciler.
"""
from __future__ import annotations

from datetime import datetime
from typing import Iterable

import httpx

from sim.common.runtime import Runtime
from sim.domain_contracts import ALL_DOMAIN_SCOPES
from sim.domains import extract, load, reconcile, transform
from sim.domains.registry import DOMAINS, Domain
from sim.extractor.worker import SapClient
from sim.loader.client import FinSightClient

SERVICE = "domain-pipeline"


class Clients:
    """The HTTP clients one runtime needs for the domain pipeline. Close with `await clients.close()`."""

    def __init__(self, runtime: Runtime) -> None:
        settings = runtime.settings
        self.sap = SapClient(runtime)
        self.finsight = FinSightClient(runtime, scopes=ALL_DOMAIN_SCOPES)
        self.admin_finsight = httpx.AsyncClient(base_url=settings.finsight_base_url, timeout=30)

    async def close(self) -> None:
        await self.sap.close()
        await self.finsight.close()
        await self.admin_finsight.aclose()


async def drain(step, *args, max_rounds: int = 1000) -> int:
    total = 0
    for _ in range(max_rounds):
        done = await step(*args)
        if not done:
            break
        total += done
    return total


def by_priority(domains: Iterable[Domain]) -> list[Domain]:
    """Domains in tier order: Tier 1 (AP, AR, bank) first, then Tier 2, then Tier 3. Within a tier the
    registry order is kept, which for Tier 3 is the dependency order PC -> CC -> FA -> budget."""
    position = {name: index for index, name in enumerate(DOMAINS)}
    return sorted(domains, key=lambda domain: (domain.schedule.tier, position[domain.name]))


async def cycle(runtime: Runtime, clients: Clients, domains: Iterable[Domain] | None = None,
                now: datetime | None = None) -> dict[str, dict]:
    """One extract-transform-load-reconcile pass per domain, in tier order. Each domain is drained
    completely before the next one starts, so after a pause (FinSight maintenance, open circuit, SAP
    catch-up at 04:45) Tier 1 data reaches FinSight first. Returns a summary per domain."""
    summary: dict[str, dict] = {}
    for domain in by_priority(domains or DOMAINS.values()):
        extracted = await extract.run_once(runtime, clients.sap, domain, now=now)
        transformed = await drain(transform.run_once, runtime, domain)
        loaded = await drain(lambda: load.run_once(runtime, clients.finsight, domain, now=now))
        reconciled = await reconcile.run_once(runtime, clients.admin_finsight, domain)
        summary[domain.name] = {"extract": extracted, "transformed": transformed, "loaded": loaded,
                                "reconciled": reconciled}
    return summary
