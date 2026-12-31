"""Shared runtime for a worker: settings, integration DB engine, logger, retry waiter and breakers."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncEngine

from sim.common import metrics
from sim.common.config import Settings, get_settings
from sim.common.db import make_engine
from sim.common.logs import JsonLogger
from sim.common.resilience import CircuitBreaker, Waiter


def _publish_breaker_state(breaker: CircuitBreaker) -> None:
    metrics.breaker_state.labels(breaker.name).set(breaker.gauge)


@dataclass
class Runtime:
    """Everything a worker needs. Fields left as None are created from the settings."""

    service: str
    settings: Settings = field(default_factory=get_settings)
    engine: AsyncEngine | None = None
    log: JsonLogger | None = None
    waiter: Waiter | None = None
    breakers: dict[str, CircuitBreaker] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.engine = self.engine or make_engine(self.settings.integration_db_url)
        self.log = self.log or JsonLogger(self.service)
        self.waiter = self.waiter or Waiter(self.settings.time_scale)

    def breaker(self, name: str) -> CircuitBreaker:
        """Return the circuit breaker called `name`, creating it on first use.

        Open times are scaled by Settings.time_scale, like the retry waits.
        """
        if name not in self.breakers:
            scale = self.settings.time_scale
            breaker = CircuitBreaker(
                name,
                open_seconds=60 * scale,
                max_open_seconds=900 * scale,
                on_change=_publish_breaker_state,
            )
            self.breakers[name] = breaker
            _publish_breaker_state(breaker)
        return self.breakers[name]

    async def close(self) -> None:
        if self.engine is not None:
            await self.engine.dispose()


async def run_forever(step, runtime: Runtime, idle_seconds: float | None = None) -> None:
    """Call `step(runtime)` in a loop. `step` returns True when it did work, so the loop runs again
    at once; otherwise it sleeps `idle_seconds` (default Settings.poll_seconds)."""
    idle = idle_seconds if idle_seconds is not None else runtime.settings.poll_seconds
    while True:
        try:
            busy = await step(runtime)
        except Exception as exc:  # keep the worker alive; the failure is logged and retried
            runtime.log.error("worker.loop.failed", f"{type(exc).__name__}: {exc}")
            busy = False
        if not busy:
            await asyncio.sleep(idle)
