"""python -m sim.reconciler : Reconciliation Service loop (metrics on :9104)."""
import asyncio

from sim.common import metrics
from sim.common.runtime import Runtime, run_forever
from sim.reconciler.worker import SERVICE, make_clients, run_once


async def main() -> None:
    metrics.serve(9104)
    rt = Runtime(SERVICE)
    sap, fs = make_clients(rt)
    rt.log.info("service.process.started", "reconciler started")

    async def step(rt: Runtime) -> bool:
        return await run_once(rt, sap, fs) > 0

    try:
        await run_forever(step, rt, idle_seconds=2.0)
    finally:
        await sap.aclose()
        await fs.aclose()
        await rt.close()


if __name__ == "__main__":
    asyncio.run(main())
