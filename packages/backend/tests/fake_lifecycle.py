"""In-memory fakes of `Driver` and `HealthCheck` for lifecycle tests.

Gate a call on an `asyncio.Event` to hold it mid-flight; tests then wait for
a call counter (or other state) by yielding to the loop, never by sleeping.
"""

import asyncio
import time
from collections import deque
from collections.abc import Callable

from hestia.services.driver_base import (
    Assessment,
    DriverDefaults,
    Observation,
    ObserveResult,
    OperationError,
    ReadyResult,
)


class FakeHealth:
    def __init__(self, observation: Observation = Observation.STOPPED):
        # Liveness: what assess() sees as up or not; `observations` (if any)
        # are used first, in order. `observe_gate` holds assess() mid-flight.
        self.observation = observation
        self.observations: deque[Observation] = deque()
        # What assess() sees in the readiness mode; None: the liveness look,
        # i.e. readiness agrees with liveness. Ignored when `assumed`.
        self.ready_observation: Observation | None = None
        self.observe_gate: asyncio.Event | None = None
        self.observe_calls = 0  # assess() calls

        # wait_ready: `ready` decides the result right away; `ready_gate`
        # holds it first. `ready_never` blocks until cancelled. `assumed` is
        # readiness mode `none`: ready unless the deadline already passed;
        # assess() then checks liveness only.
        self.ready = True
        self.assumed = False
        self.ready_gate: asyncio.Event | None = None
        self.ready_never = False
        self.deadlines: list[float] = []

        # confirm_stopped returns this (default: the current observation).
        self.confirm: Observation | None = None

    def _result(self, state: Observation) -> ObserveResult:
        return ObserveResult(state, "http", detail="fake")

    async def assess(self) -> Assessment:
        self.observe_calls += 1
        if self.observe_gate is not None:
            await self.observe_gate.wait()
        alive = self.observations.popleft() if self.observations else self.observation
        if self.assumed:
            ok = alive is Observation.RUNNING
            return Assessment(ok, self._result(alive), assumed=True)
        ready = self.ready_observation or alive
        if ready is Observation.RUNNING:
            return Assessment(True, self._result(ready))
        return Assessment(False, self._result(alive))

    async def wait_ready(self, deadline: float) -> ReadyResult:
        self.deadlines.append(deadline)
        if self.ready_never:
            await asyncio.Event().wait()
        if self.ready_gate is not None:
            await self.ready_gate.wait()
        if self.assumed:
            if time.monotonic() >= deadline:
                return ReadyResult(ok=False)
            return ReadyResult(ok=True, assumed=True)
        last = self._result(Observation.RUNNING if self.ready else Observation.UNKNOWN)
        return ReadyResult(ok=self.ready, last=last)

    async def confirm_stopped(self, timeout_s: float) -> ObserveResult:
        return self._result(self.confirm or self.observation)


class FakeDriver(DriverDefaults):
    def __init__(self, health: FakeHealth | None = None, *, manages: bool = True):
        # Linked health follows the driver: a successful start makes it
        # observe `running`, a successful stop `stopped`.
        self.health = health
        self.manages_lifecycle = manages

        self.start_calls = 0
        self.start_deadlines: list[float] = []
        self.start_gate: asyncio.Event | None = None
        self.start_error: OperationError | None = None
        self.start_cancelled = False

        self.stop_calls = 0
        self.stop_gate: asyncio.Event | None = None
        self.stop_error: OperationError | None = None
        self.idle_calls = 0
        self.idle_gate: asyncio.Event | None = None
        self.idle_error: Exception | None = None
        # Called as stop begins, e.g. to assert no request holds a lease.
        self.on_stop: Callable[[], None] | None = None

    async def start(self, deadline: float | None = None) -> None:
        self.start_calls += 1
        if deadline is not None:
            self.start_deadlines.append(deadline)
        try:
            if self.start_gate is not None:
                await self.start_gate.wait()
        except asyncio.CancelledError:
            self.start_cancelled = True
            raise
        if self.start_error is not None:
            raise self.start_error
        if self.health is not None:
            self.health.observation = Observation.RUNNING

    async def stop(self) -> None:
        self.stop_calls += 1
        if self.on_stop is not None:
            self.on_stop()
        if self.stop_gate is not None:
            await self.stop_gate.wait()
        if self.stop_error is not None:
            raise self.stop_error
        if self.health is not None:
            self.health.observation = Observation.STOPPED

    async def idle(self) -> None:
        self.idle_calls += 1
        if self.idle_gate is not None:
            await self.idle_gate.wait()
        if self.idle_error is not None:
            raise self.idle_error

    async def status(self, deadline: float | None = None) -> ObserveResult | None:
        return None
