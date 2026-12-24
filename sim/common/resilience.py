"""Circuit breaker and retry waits as specified in D4 (docs/D4_Error_Handling_Retry_Framework_v1.md).

Circuit breaker per downstream (cb-sap-odata, cb-finsight-{tenant}):
- CLOSED -> OPEN when >= 50% of the last 20 calls failed (at least 10 calls) or 5 consecutive failures;
- OPEN for 60 s, doubling on each repeated trip up to 15 min;
- HALF_OPEN lets 3 probe calls through; 3 consecutive successes close it, any failure re-opens it.
Gauge values follow D6: 0 = Closed, 1 = Open, 2 = Half-Open.
"""
from __future__ import annotations

import asyncio
import random
import time
from collections import deque
from typing import Callable

from sim.common.transforms import backoff_wait

CLOSED, OPEN, HALF_OPEN = "closed", "open", "half_open"
GAUGE_VALUE = {CLOSED: 0, OPEN: 1, HALF_OPEN: 2}


class CircuitBreaker:
    def __init__(
        self,
        name: str,
        *,
        window: int = 20,
        min_calls: int = 10,
        failure_ratio: float = 0.5,
        consecutive_failures: int = 5,
        open_seconds: float = 60.0,
        max_open_seconds: float = 900.0,
        half_open_probes: int = 3,
        close_after: int = 3,
        clock: Callable[[], float] = time.monotonic,
        on_change: Callable[["CircuitBreaker"], None] | None = None,
    ) -> None:
        self.name = name
        self.window = deque(maxlen=window)
        self.min_calls = min_calls
        self.failure_ratio = failure_ratio
        self.consecutive_limit = consecutive_failures
        self.base_open = open_seconds
        self.max_open = max_open_seconds
        self.half_open_probes = half_open_probes
        self.close_after = close_after
        self.clock = clock
        self.on_change = on_change
        self._state = CLOSED
        self._open_until = 0.0
        self._current_open = open_seconds
        self._consecutive = 0
        self._probes = 0
        self._probe_successes = 0
        self.reason: str | None = None

    @property
    def state(self) -> str:
        if self._state == OPEN and self.clock() >= self._open_until:
            self._set(HALF_OPEN)
            self._probes = 0
            self._probe_successes = 0
        return self._state

    def _set(self, state: str) -> None:
        if state != self._state:
            self._state = state
            if self.on_change:
                self.on_change(self)

    def allow(self) -> bool:
        state = self.state
        if state == CLOSED:
            return True
        if state == OPEN:
            return False
        if self._probes < self.half_open_probes:
            self._probes += 1
            return True
        return False

    def record_success(self) -> None:
        self.window.append(True)
        self._consecutive = 0
        if self.state == HALF_OPEN:
            self._probe_successes += 1
            if self._probe_successes >= self.close_after:
                self.window.clear()
                self._current_open = self.base_open
                self.reason = None
                self._set(CLOSED)

    def record_failure(self, reason: str | None = None) -> None:
        self.window.append(False)
        self._consecutive += 1
        if self.state == HALF_OPEN:
            self._trip(reason, repeated=True)
            return
        failures = self.window.count(False)
        ratio_trip = len(self.window) >= self.min_calls and failures / len(self.window) >= self.failure_ratio
        if ratio_trip or self._consecutive >= self.consecutive_limit:
            self._trip(reason, repeated=False)

    def force_open(self, reason: str) -> None:
        """Used for TENANT_LOCKED, INSUFFICIENT_SCOPE and 503 after 5 linear retries (D4)."""
        self._trip(reason, repeated=self._state != CLOSED)

    def _trip(self, reason: str | None, repeated: bool) -> None:
        if repeated:
            self._current_open = min(self.max_open, self._current_open * 2)
        self._open_until = self.clock() + self._current_open
        self.reason = reason
        self._consecutive = 0
        self._set(OPEN)
        # set() may not fire if already OPEN; refresh gauge either way
        if self.on_change:
            self.on_change(self)

    @property
    def gauge(self) -> int:
        return GAUGE_VALUE[self.state]


class Waiter:
    """Retry waits scaled by Settings.time_scale so tests can run the real policy quickly."""

    def __init__(self, time_scale: float = 1.0, rng: Callable[[float, float], float] = random.uniform) -> None:
        self.time_scale = time_scale
        self.rng = rng

    def backoff(self, attempt: int, base: float = 2.0, cap: float = 300.0) -> float:
        return backoff_wait(attempt, base=base, cap=cap, rng=self.rng)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(max(0.0, seconds * self.time_scale))
