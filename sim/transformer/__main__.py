"""Entry point for `python -m sim.transformer`: runs the Transformation Engine in a loop.

Prometheus metrics are served on port 9102.
"""
import asyncio

from sim.common import metrics
from sim.common.runtime import Runtime, run_forever
from sim.transformer.worker import SERVICE, run_once


async def main() -> None:
    metrics.serve(9102)
    runtime = Runtime(SERVICE)
    runtime.log.info("service.process.started", "transformer started")

    async def step(runtime: Runtime) -> bool:
        # Busy while there were messages to process; then poll every second
        return await run_once(runtime) > 0

    try:
        await run_forever(step, runtime, idle_seconds=1.0)
    finally:
        await runtime.close()


if __name__ == "__main__":
    asyncio.run(main())
