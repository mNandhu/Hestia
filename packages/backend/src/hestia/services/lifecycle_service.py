"""Service lifecycle: the per-instance owner of state, leases and operations.

One `ServiceLifecycle` per Service *instance* (D19). It decides, under one lock,
whether a request may use the service (a lease, D17) or must wait for a start
(D21), and whether an idle or manual stop may be claimed. Drivers only initiate
start/stop (D9); readiness, observation and stop confirmation come from the
`HealthCheck` (D11, D18, D22).

Concurrency rules this module keeps:

- Every decision runs in a locked section that never awaits, so "saw ready" and
  "took a lease", or "no leases" and "claimed the stop", are one atomic step.
- At most one operation (start, stop or observe) runs at a time. It is a task
  owned by the lifecycle with its own result; callers wait on its `done` event,
  so a caller's cancellation (client disconnect) never cancels the operation and
  a caller never reads the result of an older attempt.
- An operation always leaves `starting`/`stopping` when it ends, however it ends.
- Every start or stop produces one `OperationRecord` when it ends (ok, error or
  cancelled), built at that moment and handed to `on_operation` deferred. The
  trigger is whoever *claimed* the operation; callers that join keep it.
"""

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from hestia.services.activity import ServiceActivity
from hestia.services.driver_base import (
    Driver,
    HealthCheck,
    Observation,
    ObserveResult,
    OperationError,
)
from hestia.services.history import OperationRecord, OperationTrigger
from hestia.services.registry import Service

log = logging.getLogger(__name__)

BACKOFF_BASE_S = 5.0
BACKOFF_CAP_S = 300.0


class LifecycleState(StrEnum):
    COLD = "cold"
    STARTING = "starting"
    READY = "ready"
    STOPPING = "stopping"
    FAILED = "failed"
    UNKNOWN = "unknown"  # last observation undecided (D18)


AdmissionKind = Literal[
    "queue_full", "start_failed", "start_timeout", "start_cooldown", "state_unknown"
]
OperationKind = Literal["start", "stop", "observe"]
LifecycleErrorKind = Literal["no_driver", "state_unknown", "closed", "reconfigured"]


class AdmissionError(Exception):
    """A request can't be admitted to the service (the proxy answers 503)."""

    def __init__(
        self,
        kind: AdmissionKind,
        message: str,
        *,
        retry_after_s: float | None = None,
        error: OperationError | None = None,
    ):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.retry_after_s = retry_after_s
        # The failed operation's error, for `start_failed` (kind, exit code).
        self.error = error


class LifecycleError(Exception):
    """A control action (start/stop) that can't apply to this service (→ 409)."""

    def __init__(self, kind: LifecycleErrorKind, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = message


@dataclass(eq=False)
class _Operation:
    kind: OperationKind
    force: bool = False  # stop: skip the drain
    # Who claimed it (observes are never recorded; their trigger is unused).
    trigger: OperationTrigger = "manual"
    started_mono: float = field(default_factory=time.monotonic)
    started_at: float = field(default_factory=time.time)
    done: asyncio.Event = field(default_factory=asyncio.Event)
    # Set by a release() that brings leases to 0, or by a force escalation.
    drain_wake: asyncio.Event = field(default_factory=asyncio.Event)
    error: OperationError | None = None
    observation: ObserveResult | None = None
    cancelled: bool = False
    task: asyncio.Task | None = None


_OpBody = Callable[[_Operation], Coroutine[Any, Any, None]]


class Lease:
    """A request's claim on the service. Release exactly once (sync, idempotent),
    from the proxy's `finally`, possibly in a cancelled scope."""

    __slots__ = ("_lifecycle", "_released")

    def __init__(self, lifecycle: "ServiceLifecycle"):
        # Bound to the granting instance: a hot-swapped instance can't be
        # decremented by an old lease (D19).
        self._lifecycle = lifecycle
        self._released = False

    @property
    def released(self) -> bool:
        return self._released

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._lifecycle._release()

    def __enter__(self) -> "Lease":
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


class ServiceLifecycle:
    def __init__(
        self,
        service: Service,
        driver: Driver,
        health: HealthCheck,
        *,
        on_change: Callable[[], None] | None = None,
        on_operation: Callable[[OperationRecord], None] | None = None,
        backoff_base_s: float = BACKOFF_BASE_S,
        backoff_cap_s: float = BACKOFF_CAP_S,
    ):
        self.service = service
        self._driver = driver
        self._health = health
        self._on_change = on_change
        self._on_operation = on_operation
        self._backoff_base_s = backoff_base_s
        self._backoff_cap_s = backoff_cap_s

        self._managed = driver.manages_lifecycle
        self._lock = asyncio.Lock()
        self._activity = ServiceActivity()
        self._state = LifecycleState.UNKNOWN
        # Bumped on every state change; an observation only applies if nothing
        # moved the state while it ran.
        self._generation = 0
        self._waiting = 0
        self._op: _Operation | None = None
        self._last_observation: ObserveResult | None = None
        self._last_error: OperationError | None = None
        self._ready_assumed = False
        self._failures = 0
        self._cooldown_until = 0.0
        self._closed = False
        self._relinquished = False
        self._notify_pending = False

    # --- views ---

    @property
    def state(self) -> LifecycleState:
        return self._state

    @property
    def manages_lifecycle(self) -> bool:
        return self._managed

    @property
    def in_flight(self) -> int:
        return self._activity.in_flight

    @property
    def waiting(self) -> int:
        return self._waiting

    def idle_for(self, now: float | None = None) -> float:
        return self._activity.idle_for(now)

    @property
    def last_observation(self) -> ObserveResult | None:
        return self._last_observation

    @property
    def last_error(self) -> OperationError | None:
        return self._last_error

    @property
    def ready_assumed(self) -> bool:
        """True when `ready` came from readiness mode `none` (nothing checked)."""
        return self._ready_assumed

    @property
    def consecutive_failures(self) -> int:
        return self._failures

    def cooldown_remaining_s(self, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        return max(0.0, self._cooldown_until - now)

    @property
    def current_operation(self) -> OperationKind | None:
        return self._op.kind if self._op else None

    # --- request path ---

    async def acquire(self) -> Lease:
        """Take a lease, waking the service if needed. Raises AdmissionError."""
        if not self._managed:
            # `none`: Hestia never starts it and never waits on it.
            return self._grant()
        async with self._lock:
            if self._closed:
                raise AdmissionError("start_failed", "Hestia is shutting down")
            if self._state is LifecycleState.READY:
                return self._grant()
            if self._waiting >= self.service.max_waiting:
                raise AdmissionError(
                    "queue_full",
                    f"{self.service.max_waiting} requests already waiting for "
                    f"{self.service.id!r}",
                )
            self._waiting += 1
        self._changed()
        deadline = time.monotonic() + self.service.start_timeout_s
        try:
            async with asyncio.timeout_at(_loop_time_at(deadline)):
                return await self._wait_for_lease(deadline)
        except TimeoutError:
            raise AdmissionError(
                "start_timeout",
                f"{self.service.id!r} not ready within {self.service.start_timeout_s:g}s",
            ) from None
        finally:
            # Every exit path, including cancellation (client gone).
            self._waiting -= 1
            self._changed()

    async def _wait_for_lease(self, deadline: float) -> Lease:
        while True:
            async with self._lock:
                if self._closed:
                    raise AdmissionError("start_failed", "Hestia is shutting down")
                if time.monotonic() >= deadline:
                    # A loop stall can resume us past the deadline before the
                    # timeout fires; the bound is from arrival (D21).
                    raise TimeoutError
                if self._state is LifecycleState.READY:
                    # Same step as seeing `ready`: no stop can slip in between.
                    return self._grant()
                op = self._op or self._claim_toward_ready(
                    respect_cooldown=True, trigger="request"
                )
            await op.done.wait()
            # Judge by the operation we waited on, never by newer state.
            if op.cancelled:
                raise AdmissionError("start_failed", "Hestia is shutting down")
            if op.kind == "start" and op.error is not None:
                raise AdmissionError(
                    "start_failed",
                    f"{self.service.id!r} failed to start: {op.error}",
                    error=op.error,
                )
            if op.kind == "observe" and _undecided(op):
                raise AdmissionError(
                    "state_unknown",
                    f"can't tell whether {self.service.id!r} is running",
                )
            # Stops, successful starts and decided observations: look again.

    def _claim_toward_ready(
        self, *, respect_cooldown: bool, trigger: OperationTrigger
    ) -> _Operation:
        """Under the lock, with no operation running and the state not ready:
        begin the operation that moves toward `ready`."""
        if self._closed:
            raise AdmissionError("start_failed", "Hestia is shutting down")
        if self._relinquished:
            # A config edit replaced or removed this instance. It still serves
            # leases while ready, but must never start the service with a stale
            # definition (D19). The caller retries against the new instance.
            raise AdmissionError(
                "start_failed",
                f"{self.service.id!r} was reconfigured or removed; retry",
            )
        if respect_cooldown:
            remaining = self.cooldown_remaining_s()
            if remaining > 0:
                raise AdmissionError(
                    "start_cooldown",
                    f"{self.service.id!r} failed to start recently; retrying in "
                    f"{remaining:.0f}s",
                    retry_after_s=remaining,
                    error=self._last_error,
                )
        if self._state is LifecycleState.UNKNOWN:
            # Never start from `unknown` without a fresh observation (D18).
            return self._begin("observe", self._run_observe)
        if self._state in (LifecycleState.COLD, LifecycleState.FAILED):
            return self._begin(
                "start", self._run_start, LifecycleState.STARTING, trigger=trigger
            )
        raise AssertionError(f"{self._state} with no operation running")

    def _grant(self) -> Lease:
        self._activity.in_flight += 1
        self._activity.last_activity = time.monotonic()
        self._changed()
        return Lease(self)

    def _release(self) -> None:
        # Sync on purpose: called from the proxy's `finally`. Admission is closed
        # while stopping, so a drain only ever sees the count go down.
        self._activity.in_flight = max(0, self._activity.in_flight - 1)
        self._activity.last_activity = time.monotonic()
        if self._activity.in_flight == 0 and self._op is not None:
            self._op.drain_wake.set()
        self._changed()

    # --- control path ---

    async def start(self) -> None:
        """Start (or join the start in progress) and return once `ready`.
        Raises the start's OperationError. Ignores the failed-start cooldown:
        an explicit start is the owner's call (D24)."""
        self._require_managed()
        while True:
            async with self._lock:
                if self._state is LifecycleState.READY:
                    return
                if self._closed:
                    raise LifecycleError("closed", "Hestia is shutting down")
                try:
                    op = self._op or self._claim_toward_ready(
                        respect_cooldown=False, trigger="manual"
                    )
                except AdmissionError as e:
                    raise LifecycleError("closed", e.message) from None
            await op.done.wait()
            if op.kind == "start" and not op.cancelled:
                if op.error is not None:
                    raise op.error
                return
            if op.kind == "observe" and _undecided(op):
                raise LifecycleError(
                    "state_unknown",
                    f"can't tell whether {self.service.id!r} is running",
                )

    async def stop(self, force: bool = False) -> None:
        """Stop (or join the stop in progress). Drains leases unless `force`
        (D24). Returns once `cold`; raises the stop's OperationError otherwise.

        From `unknown` it observes first (D18); if that is still undecided the
        stop is issued anyway: stop commands are idempotent and the stop is
        confirmed by observation, so this can only make the state better known.
        """
        self._require_managed()
        # Generation at which an undecided observation was made: it only excuses
        # a stop from that same `unknown`, not a later one (D18).
        undecided_at: int | None = None
        while True:
            async with self._lock:
                op = self._op
                if op is not None and op.kind == "stop" and force and not op.force:
                    op.force = True  # escalate a draining stop
                    op.drain_wake.set()
                if op is None:
                    state = self._state
                    if state is LifecycleState.COLD:
                        return
                    if self._closed:
                        raise LifecycleError("closed", "Hestia is shutting down")
                    if (
                        state is LifecycleState.UNKNOWN
                        and undecided_at != self._generation
                    ):
                        op = self._begin("observe", self._run_observe)
                    else:
                        op = self._claim_stop(force, trigger="manual")
            await op.done.wait()
            if op.kind == "stop" and not op.cancelled:
                if op.error is not None:
                    raise op.error
                return
            if op.kind == "observe" and _undecided(op):
                undecided_at = self._generation

    async def stop_if_idle(
        self, idle_timeout_s: float, now: float | None = None
    ) -> bool:
        """For the idle monitor: atomically claim a stop if the service is
        `ready`, holds no leases, has no waiters and has been idle long enough
        (D8, D17)."""
        if not self._managed:
            return False
        async with self._lock:
            if (
                self._closed
                or self._state is not LifecycleState.READY
                or self._op is not None
                or self._activity.in_flight
                # Woken waiters not yet holding their lease: not idle, and
                # stopping now would starve them.
                or self._waiting
                or self._activity.idle_for(now) < idle_timeout_s
            ):
                return False
            self._claim_stop(force=False, trigger="idle")
            return True

    def _claim_stop(self, force: bool, *, trigger: OperationTrigger) -> _Operation:
        # Closes admission: new requests now wait for the stop, then wake it again.
        return self._begin(
            "stop",
            self._run_stop,
            LifecycleState.STOPPING,
            force=force,
            trigger=trigger,
        )

    async def reconcile(self) -> ObserveResult | None:
        """Observe and adopt the result (boot, D24): running → `ready` (the idle
        clock starts now), stopped → `cold`, undecided → `unknown`. Joins an
        observation in progress; returns None without observing while a
        start/stop runs (that operation decides the state)."""
        async with self._lock:
            op = self._op
            if op is None:
                if self._closed:
                    return None
                op = self._begin("observe", self._run_observe)
            elif op.kind != "observe":
                return None
        await op.done.wait()
        return op.observation

    def relinquish(self) -> None:
        """A config edit replaced or removed this instance (D19). It is left as
        it is: leases already granted finish here, and requests that reach it
        while `ready` are still served. It never starts the service again and
        its operation records are no longer wanted."""
        self._relinquished = True
        self._on_operation = None

    @property
    def relinquished(self) -> bool:
        return self._relinquished

    async def aclose(self) -> None:
        """Shutdown: cancel the running operation, if any."""
        self._closed = True
        op = self._op
        if op is None or op.task is None:
            return
        op.task.cancel()
        # asyncio.wait never raises the task's outcome, so only a cancellation
        # of *our* caller propagates from here.
        await asyncio.wait([op.task])
        if not op.done.is_set():
            # Cancelled before its first step: its own cleanup never ran.
            self._finish_cancelled(op)

    def _require_managed(self) -> None:
        if not self._managed:
            raise LifecycleError(
                "no_driver",
                f"{self.service.id!r} has driver 'none': Hestia doesn't start or stop it",
            )
        if self._relinquished:
            # Never expected (control actions keep their instance busy, so a
            # config edit can't replace it meanwhile); never act on a stale one.
            raise LifecycleError(
                "reconfigured", f"{self.service.id!r} was reconfigured; retry"
            )

    # --- operations ---

    def _begin(
        self,
        kind: OperationKind,
        body: _OpBody,
        state: LifecycleState | None = None,
        *,
        force: bool = False,
        trigger: OperationTrigger = "manual",
    ) -> _Operation:
        """Under the lock: set the new state first so the next caller sees it,
        then launch the operation task. Everything the body reads is set before
        the task exists (an eager task factory runs it inline)."""
        op = _Operation(kind, force=force, trigger=trigger)
        self._op = op
        if state is not None:
            self._set_state(state)
        else:
            self._changed()
        op.task = asyncio.get_running_loop().create_task(
            self._run(op, body), name=f"hestia:{self.service.id}:{kind}"
        )
        return op

    async def _run(self, op: _Operation, body: _OpBody) -> None:
        try:
            await body(op)
        except asyncio.CancelledError:
            self._finish_cancelled(op)
            raise
        except Exception as e:
            # A driver/health bug must not wedge the service in starting/stopping.
            log.exception("%s: %s operation crashed", self.service.id, op.kind)
            if op.kind != "observe":
                err = OperationError("exec_failed", f"internal error: {e}")
                op.error = self._last_error = err
                if op.kind == "start":
                    self._back_off()
                    self._set_state(LifecycleState.FAILED)
                else:
                    self._set_state(LifecycleState.UNKNOWN)
            self._end(op)
        else:
            self._end(op)

    def _end(self, op: _Operation) -> None:
        if self._op is op:
            self._op = None
        op.done.set()
        self._changed()
        if op.kind != "observe":
            self._record(op)

    def _record(self, op: _Operation) -> None:
        # Built now, so `final_state` and the duration are this operation's;
        # only the hook call is deferred (same reasons as `_changed`).
        if self._on_operation is None:
            return
        if op.cancelled:
            outcome = "cancelled"
        elif op.error is not None:
            outcome = "error"
        else:
            outcome = "ok"
        rec = OperationRecord(
            service_id=self.service.id,
            kind="start" if op.kind == "start" else "stop",
            trigger=op.trigger,
            started_at=op.started_at,
            duration_s=time.monotonic() - op.started_mono,
            outcome=outcome,
            final_state=self._state.value,
            error=op.error,
            force=op.force,
        )
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.call_soon(self._emit, rec)

    def _emit(self, rec: OperationRecord) -> None:
        hook = self._on_operation
        if hook is None:
            return  # relinquished meanwhile
        try:
            hook(rec)
        except BaseException:
            log.exception("%s: on_operation hook failed", self.service.id)

    def _finish_cancelled(self, op: _Operation) -> None:
        # Interrupted mid-start/stop: nothing can tell us the outcome now (D20).
        op.cancelled = True
        if op.kind != "observe" and self._op is op:
            self._set_state(LifecycleState.UNKNOWN)
        self._end(op)

    async def _run_start(self, op: _Operation) -> None:
        deadline = time.monotonic() + self.service.start_timeout_s
        try:
            await self._driver.start()
            ready = await self._health.wait_ready(deadline)
        except OperationError as e:
            await self._start_failed(op, e)
            return
        if ready.last is not None:
            self._last_observation = ready.last
        if not ready.ok:
            await self._start_failed(
                op,
                OperationError(
                    "start_timeout",
                    f"not ready within {self.service.start_timeout_s:g}s "
                    f"({self.service.readiness_mode} readiness)",
                ),
            )
            return
        async with self._lock:
            self._ready_assumed = ready.assumed
            self._last_error = None
            self._enter_ready()

    async def _start_failed(self, op: _Operation, error: OperationError) -> None:
        state = LifecycleState.FAILED
        if error.kind in ("command_timeout", "start_timeout"):
            # A timed-out start may have half-happened: look once (D20).
            obs = await self._health.observe()
            self._last_observation = obs
            if obs.state is Observation.UNKNOWN:
                state = LifecycleState.UNKNOWN
        async with self._lock:
            op.error = self._last_error = error
            self._back_off()
            self._set_state(state)

    def _back_off(self) -> None:
        self._failures += 1
        # Exponent clamped: 2**1024 overflows a float long before the cap applies.
        exponent = min(self._failures - 1, 32)
        delay = min(self._backoff_base_s * 2.0**exponent, self._backoff_cap_s)
        self._cooldown_until = time.monotonic() + delay

    def _enter_ready(self) -> None:
        self._failures = 0
        self._cooldown_until = 0.0
        # The idle clock starts now, not at the last request before the start.
        self._activity.last_activity = time.monotonic()
        self._set_state(LifecycleState.READY)

    async def _run_stop(self, op: _Operation) -> None:
        while not op.force and self._activity.in_flight > 0:
            op.drain_wake.clear()
            await op.drain_wake.wait()
        try:
            await self._driver.stop()
        except OperationError as e:
            # Did it stop anyway? Only an observation can say.
            obs = await self._health.observe()
            self._last_observation = obs
            async with self._lock:
                self._last_error = e
                if obs.state is Observation.STOPPED:
                    self._set_state(LifecycleState.COLD)
                elif obs.state is Observation.RUNNING:
                    op.error = e
                    self._enter_ready()
                else:
                    op.error = e
                    self._set_state(LifecycleState.UNKNOWN)
            return
        obs = await self._health.confirm_stopped(self.service.stop_confirm_s)
        self._last_observation = obs
        async with self._lock:
            if obs.state is Observation.STOPPED:
                self._last_error = None
                self._set_state(LifecycleState.COLD)
                return
            op.error = self._last_error = OperationError(
                "stop_unconfirmed",
                f"stop exited 0 but {self.service.id!r} was not observed stopped "
                f"within {self.service.stop_confirm_s:g}s (last: {obs.state})",
            )
            self._set_state(LifecycleState.UNKNOWN)

    async def _run_observe(self, op: _Operation) -> None:
        generation = self._generation
        obs = await self._health.observe()
        async with self._lock:
            op.observation = self._last_observation = obs
            if self._generation != generation:
                return  # something else moved the state meanwhile; it wins
            if obs.state is Observation.RUNNING:
                if self._state is not LifecycleState.READY:
                    self._ready_assumed = False
                    self._enter_ready()
            elif obs.state is Observation.STOPPED:
                self._set_state(LifecycleState.COLD)
            else:
                self._set_state(LifecycleState.UNKNOWN)

    # --- change notification ---

    def _set_state(self, state: LifecycleState) -> None:
        if state is self._state:
            return
        log.info("%s: %s -> %s", self.service.id, self._state, state)
        self._state = state
        self._generation += 1
        self._changed()

    def _changed(self) -> None:
        # Deferred, coalesced, and never inline: a hook that raises (anything,
        # even CancelledError) or re-enters can't interrupt a half-done update
        # of counters or operations. Listeners read the current state anyway.
        if self._on_change is None or self._notify_pending:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop (sync release at interpreter teardown)
        self._notify_pending = True
        loop.call_soon(self._notify)

    def _notify(self) -> None:
        self._notify_pending = False
        assert self._on_change is not None
        try:
            self._on_change()
        except BaseException:
            log.exception("%s: on_change hook failed", self.service.id)


def _loop_time_at(deadline: float) -> float:
    """Convert a time.monotonic() deadline to the running loop's clock."""
    return asyncio.get_running_loop().time() + (deadline - time.monotonic())


def _undecided(op: _Operation) -> bool:
    return op.observation is None or op.observation.state is Observation.UNKNOWN
