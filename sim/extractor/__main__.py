"""Entry point for `python -m sim.extractor`: runs the SAP Extraction Agent in a loop.

Prometheus metrics are served on port 9101.
"""
import asyncio

from sim.common import metrics
from sim.common.runtime import Runtime, run_forever
from sim.extractor.worker import SERVICE, SapClient, run_once


async def main() -> None:
    metrics.serve(9101)
    runtime = Runtime(SERVICE)
    sap = SapClient(runtime)
    runtime.log.info("service.process.started",
                     f"extractor started, ODP interval {runtime.settings.extract_interval_minutes} min")

    async def step(runtime: Runtime) -> bool:
        await run_once(runtime, sap)
        # Always wait the poll interval before the next call; run_once itself enforces the ODP interval
        return False

    try:
        await run_forever(step, runtime)
    finally:
        await sap.close()
        await runtime.close()


if __name__ == "__main__":
    asyncio.run(main())
