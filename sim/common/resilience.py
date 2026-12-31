"""Circuit breaker and retry waits used for calls to SAP and FinSight.

There is one circuit breaker per downstream system (cb-sap-odata, cb-finsight-{tenant}):
- CLOSED -> OPEN when at least 50% of the last 20 calls failed (counting only once there are at
  least 10 calls), or after 5 failures in a row.
- OPEN stays open for 60 s. Each repeated trip doubles that time, up to 15 minutes.
- HALF_OPEN lets 3 probe calls through. 3 successes in a row close it; any failure opens it again.
The circuit_breaker_state gauge uses 0 = Closed, 1 = Open, 2 = Half-Open.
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
    """Tracks recent call results for one downstream system and decides whether a call may go out.

    Callers ask `allow()` before a call and report the outcome with `record_success()` or
    `record_failure()`. `on_change` is called whenever the state changes (used to update metrics).
    """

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
        self.window = deque(maxlen=window)  # True = success, False = failure, newest last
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
        self._open_until = 0.0  # clock() value at which OPEN turns into HALF_OPEN
        self._open_seconds = open_seconds  # length of the next open period
        self._consecutive_failures = 0
        self._probes_allowed = 0
        self._probe_successes = 0
        self.reason: str | None = None

    @property
    def state(self) -> str:
        """Current state. Reading it moves OPEN to HALF_OPEN once the open period has passed."""
        if self._state == OPEN and self.clock() >= self._open_until:
            self._set_state(HALF_OPEN)
            self._probes_allowed = 0
            self._probe_successes = 0
        return self._state

    def _set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            if self.on_change:
                self.on_change(self)

    def allow(self) -> bool:
        """True if a call may go out now. In HALF_OPEN, only the first few probe calls are allowed."""
        state = self.state
        if state == CLOSED:
            return True
        if state == OPEN:
            return False
        if self._probes_allowed < self.half_open_probes:
            self._probes_allowed += 1
            return True
        return False

    def record_success(self) -> None:
        self.window.append(True)
        self._consecutive_failures = 0
        if self.state == HALF_OPEN:
            self._probe_successes += 1
            if self._probe_successes >= self.close_after:
                self.window.clear()
                self._open_seconds = self.base_open
                self.reason = None
                self._set_state(CLOSED)

    def record_failure(self, reason: str | None = None) -> None:
        self.window.append(False)
        self._consecutive_failures += 1
        if self.state == HALF_OPEN:
            self._trip(reason, repeated=True)
            return
        failures = self.window.count(False)
        enough_calls = len(self.window) >= self.min_calls
        ratio_trip = enough_calls and failures / len(self.window) >= self.failure_ratio
        if ratio_trip or self._consecutive_failures >= self.consecutive_limit:
            self._trip(reason, repeated=False)

    def force_open(self, reason: str) -> None:
        """Open the circuit at once, for errors where waiting is the only option
        (TENANT_LOCKED, INSUFFICIENT_SCOPE, or 503 after 5 linear retries)."""
        self._trip(reason, repeated=self._state != CLOSED)

    def _trip(self, reason: str | None, repeated: bool) -> None:
        if repeated:
            self._open_seconds = min(self.max_open, self._open_seconds * 2)
        self._open_until = self.clock() + self._open_seconds
        self.reason = reason
        self._consecutive_failures = 0
        self._set_state(OPEN)
        # _set_state does not call on_change when the state was already OPEN; refresh the gauge anyway
        if self.on_change:
            self.on_change(self)

    @property
    def gauge(self) -> int:
        """State as the number exported by the circuit_breaker_state gauge."""
        return GAUGE_VALUE[self.state]


class Waiter:
    """Retry waits scaled by Settings.time_scale so tests can run the real retry policy quickly."""

    def __init__(
        self, time_scale: float = 1.0, rng: Callable[[float, float], float] = random.uniform
    ) -> None:
        self.time_scale = time_scale
        self.rng = rng

    def backoff(self, attempt: int, base: float = 2.0, cap: float = 300.0) -> float:
        """Seconds to wait before retry number `attempt` (exponential backoff with jitter, unscaled)."""
        return backoff_wait(attempt, base=base, cap=cap, rng=self.rng)

    async def sleep(self, seconds: float) -> None:
        """Sleep for `seconds` multiplied by time_scale."""
        await asyncio.sleep(max(0.0, seconds * self.time_scale))
