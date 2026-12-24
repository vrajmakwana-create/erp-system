"""python -m sim.loader : FinSight Loader loop (metrics on :9103)."""
import asyncio

from sim.common import metrics
from sim.common.runtime import Runtime, run_forever
from sim.loader.client import FinSightClient
from sim.loader.worker import SERVICE, run_once


async def main() -> None:
    metrics.serve(9103)
    rt = Runtime(SERVICE)
    fs = FinSightClient(rt)
    rt.log.info("service.process.started", "loader started")

    async def step(rt: Runtime) -> bool:
        return await run_once(rt, fs) > 0

    try:
        await run_forever(step, rt, idle_seconds=1.0)
    finally:
        await fs.close()
        await rt.close()


if __name__ == "__main__":
    asyncio.run(main())
