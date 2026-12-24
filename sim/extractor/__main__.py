"""python -m sim.extractor : SAP Extraction Agent loop (metrics on :9101)."""
import asyncio

from sim.common import metrics
from sim.common.runtime import Runtime, run_forever
from sim.extractor.worker import SERVICE, SapClient, run_once


async def main() -> None:
    metrics.serve(9101)
    rt = Runtime(SERVICE)
    sap = SapClient(rt)
    rt.log.info("service.process.started", f"extractor started, ODP interval {rt.settings.extract_interval_minutes} min")

    async def step(rt: Runtime) -> bool:
        await run_once(rt, sap)
        return False

    try:
        await run_forever(step, rt)
    finally:
        await sap.close()
        await rt.close()


if __name__ == "__main__":
    asyncio.run(main())
