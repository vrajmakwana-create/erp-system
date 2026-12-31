"""`python -m sim.reconciler` runs the Reconciliation Service in a loop (metrics on port 9104)."""
import asyncio

from sim.common import metrics
from sim.common.runtime import Runtime, run_forever
from sim.reconciler.worker import SERVICE, make_clients, run_once


async def main() -> None:
    metrics.serve(9104)
    runtime = Runtime(SERVICE)
    sap, finsight = make_clients(runtime)
    runtime.log.info("service.process.started", "reconciler started")

    async def step(runtime: Runtime) -> bool:
        return await run_once(runtime, sap, finsight) > 0

    try:
        await run_forever(step, runtime, idle_seconds=2.0)
    finally:
        await sap.aclose()
        await finsight.aclose()
        await runtime.close()


if __name__ == "__main__":
    asyncio.run(main())
