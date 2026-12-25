"""`python -m sim.loader` runs the FinSight Loader in a loop and serves its metrics on port 9103."""
import asyncio

from sim.common import metrics
from sim.common.runtime import Runtime, run_forever
from sim.loader.client import FinSightClient
from sim.loader.worker import SERVICE, run_once


async def main() -> None:
    metrics.serve(9103)
    runtime = Runtime(SERVICE)
    finsight = FinSightClient(runtime)
    runtime.log.info("service.process.started", "loader started")

    async def step(runtime: Runtime) -> bool:
        return await run_once(runtime, finsight) > 0

    try:
        await run_forever(step, runtime, idle_seconds=1.0)
    finally:
        await finsight.close()
        await runtime.close()


if __name__ == "__main__":
    asyncio.run(main())
