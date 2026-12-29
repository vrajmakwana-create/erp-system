"""Entry point for `python -m sim.domains`: runs the pipeline for SRC-002..SRC-012 in a loop.

Prometheus metrics are served on port 9105.
"""
import asyncio

from sim.common import metrics
from sim.common.runtime import Runtime, run_forever
from sim.domains.pipeline import SERVICE, Clients, cycle


async def main() -> None:
    metrics.serve(9105)
    runtime = Runtime(SERVICE)
    clients = Clients(runtime)
    runtime.log.info("service.process.started",
                     f"domain pipeline started for 11 domains, ODP interval {runtime.settings.extract_interval_minutes} min")

    async def step(runtime: Runtime) -> bool:
        await cycle(runtime, clients)
        return False  # wait the poll interval; the extractor enforces the ODP interval per provider

    try:
        await run_forever(step, runtime)
    finally:
        await clients.close()
        await runtime.close()


if __name__ == "__main__":
    asyncio.run(main())
