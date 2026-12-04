"""In-memory fakes of `Driver` and `HealthCheck` for lifecycle tests.

Gate any call on an `asyncio.Event` to hold it mid-flight; every call is
counted and announces itself on an `*_entered` event, so tests sequence races
with events instead of sleeps.
"""

import asyncio
from collections import deque
from collections.abc import Callable

from hestia.services.driver_base import (
    Observation,
    ObserveResult,
    OperationError,
    ReadyResult,
)


class FakeHealth:
    def __init__(self, observation: Observation = Observation.STOPPED):
        # What observe() returns; `observations` (if any) are used first, in order.
        self.observation = observation
        self.observations: deque[Observation] = deque()
        self.observe_gate: asyncio.Event | None = None
        self.observe_calls = 0
        self.observe_entered = asyncio.Event()

        # wait_ready: `ready` decides the result right away; `ready_gate`
        # holds it first. `ready_never` blocks until cancelled.
        self.ready = True
        self.assumed = False
        self.ready_gate: asyncio.Event | None = None
        self.ready_never = False
        self.wait_ready_calls = 0
        self.wait_ready_entered = asyncio.Event()
        self.deadlines: list[float] = []

        # confirm_stopped returns this (default: the current observation).
        self.confirm: Observation | None = None
        self.confirm_calls = 0

    def _result(self, state: Observation) -> ObserveResult:
        return ObserveResult(state, "http", detail="fake")

    async def observe(self) -> ObserveResult:
        self.observe_calls += 1
        self.observe_entered.set()
        if self.observe_gate is not None:
            await self.observe_gate.wait()
        state = self.observations.popleft() if self.observations else self.observation
        return self._result(state)

    async def wait_ready(self, deadline: float) -> ReadyResult:
        self.wait_ready_calls += 1
        self.deadlines.append(deadline)
        self.wait_ready_entered.set()
        if self.ready_never:
            await asyncio.Event().wait()
        if self.ready_gate is not None:
            await self.ready_gate.wait()
        if self.assumed:
            return ReadyResult(ok=True, assumed=True)
        last = self._result(Observation.RUNNING if self.ready else Observation.UNKNOWN)
        return ReadyResult(ok=self.ready, last=last)

    async def confirm_stopped(self, timeout_s: float) -> ObserveResult:
        self.confirm_calls += 1
        return self._result(self.confirm or self.observation)


class FakeDriver:
    def __init__(self, health: FakeHealth | None = None, *, manages: bool = True):
        # Linked health follows the driver: a successful start makes it
        # observe `running`, a successful stop `stopped`.
        self.health = health
        self.manages_lifecycle = manages

        self.start_calls = 0
        self.start_gate: asyncio.Event | None = None
        self.start_error: OperationError | None = None
        self.start_entered = asyncio.Event()
        self.start_cancelled = False

        self.stop_calls = 0
        self.stop_gate: asyncio.Event | None = None
        self.stop_error: OperationError | None = None
        self.stop_entered = asyncio.Event()
        # Called as stop begins, e.g. to assert no request holds a lease.
        self.on_stop: Callable[[], None] | None = None

    async def start(self) -> None:
        self.start_calls += 1
        self.start_entered.set()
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
        self.stop_entered.set()
        if self.on_stop is not None:
            self.on_stop()
        if self.stop_gate is not None:
            await self.stop_gate.wait()
        if self.stop_error is not None:
            raise self.stop_error
        if self.health is not None:
            self.health.observation = Observation.STOPPED

    async def status(self) -> ObserveResult | None:
        return None
