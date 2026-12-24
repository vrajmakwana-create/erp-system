"""python -m sim.transformer : Transformation Engine loop (metrics on :9102)."""
import asyncio

from sim.common import metrics
from sim.common.runtime import Runtime, run_forever
from sim.transformer.worker import SERVICE, run_once


async def main() -> None:
    metrics.serve(9102)
    rt = Runtime(SERVICE)
    rt.log.info("service.process.started", "transformer started")

    async def step(rt: Runtime) -> bool:
        return await run_once(rt) > 0

    try:
        await run_forever(step, rt, idle_seconds=1.0)
    finally:
        await rt.close()


if __name__ == "__main__":
    asyncio.run(main())
