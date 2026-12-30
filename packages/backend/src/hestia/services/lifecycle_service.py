"""Service lifecycle: the per-instance owner of state, leases and operations.

One `ServiceLifecycle` per Service *instance* (D19). It decides, under one lock,
whether a request may use the service (a lease, D17) or must wait for a start
(D21), and whether an idle or manual stop may be claimed. Drivers only initiate
start/stop (D9); readiness, observation and stop confirmation come from the
`HealthCheck` (D11, D18, D22).

Readiness and liveness:

- **A Service becomes `ready` only after its configured readiness check
  passes** (D22). That holds for every path into `ready`: a start whose
  readiness wait passes, a start that ran out of time but passes one late
  look, a stop that failed, recovery from `unknown`, and boot reconciliation.
  The paths after the first all go through one `HealthCheck.assess()`, which
  checks readiness, then liveness if readiness failed, under one deadline.
- In readiness mode `none` readiness is assumed: a start whose command exits
  0 in time is `ready` (assumed). Every other path into `ready` must still
  establish liveness: the status command if there is one, else a TCP
  connect, never the default HTTP health path.
- Liveness (`observe()`) on its own never grants leases. It only decides
  whether Hestia is responsible for cleaning up a running process: a service
  that is up but not ready is `failed` owing a stop (`_owed`), and the idle
  monitor stops it once idle. Found at boot or on recovery it costs no
  cooldown: Hestia made no start.
- `unknown` (no look could decide) is looked at again by the idle monitor
  once per idle timeout (`recheck_if_due`), so a launch or stop whose outcome
  stayed uncertain is still settled, and cleaned up, without a request.
- A failed start that may still take effect (the launcher timed out or was
  killed by a signal, or readiness ran out) and was seen down is `failed`
  owing one more look: a handed-off launch can come up later. The idle
  monitor makes that look (`recheck_if_due`); it settles like any look.
  That look, and the first recheck of an `unknown` left by such a start,
  wait at least the start timeout the launch had.
- A stop during a start (D42) takes over at once: it cancels the start, ends
  its command, then runs the stop command and confirms as usual. If the start
  command hadn't returned yet, the launch may still take effect, so the
  service is then `cold` owing a look, as after a launcher that timed out.
- What a `failed` service is owed (a stop, a look, nothing) survives a retry
  that fails without a look; `ready`, `cold` or a look replace it. A look
  owed also survives a stop: the service is then `cold` owing it.

Concurrency rules this module keeps:

- Every decision runs in a locked section that never awaits, so "saw ready" and
  "took a lease", or "no leases" and "claimed the stop", are one atomic step.
- At most one operation (start, stop or observe) runs at a time. It is a task
  owned by the lifecycle with its own result (a stop that cancels a start is
  the running operation from then on, and first waits for the start's task to
  end); callers wait on its `done` event,
  so a caller's cancellation (client disconnect) never cancels the operation and
  a caller never reads the result of an older attempt.
- An operation always leaves `starting`/`stopping` when it ends, however it ends.
- Every start or stop produces one `OperationRecord` when it ends (ok, error or
  cancelled), built at that moment and handed to `on_operation` deferred
  (or sooner, by `flush_records` when the instance is relinquished). The
  trigger is whoever *claimed* the operation; callers that join keep it.
  Records are authored here only, and count operations, not calls: a call
  that runs no start or stop (a `start()` of a `ready` service, or one whose
  observation stays undecided) produces none.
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
    Assessment,
    Driver,
    HealthCheck,
    Observation,
    ObserveResult,
    OperationError,
)
from hestia.services.history import OperationRecord, OperationTrigger
from hestia.services.registry import Service
from hestia.services.service_arguments import Choice, ServiceArguments
from hestia.services.service_nodes import ServiceNodes
from hestia.services.service_options import ServiceOptions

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
    "queue_full",
    "start_failed",  # the start this request waited on failed
    "start_timeout",
    "start_cooldown",
    "start_cancelled",  # the start this request waited on was stopped (D42)
    "state_unknown",
    "shutting_down",  # Hestia is shutting down
    "reconfigured",  # a config edit replaced or removed this instance; retry
    "held",  # kept off by its owner until started or resumed (D34)
]
OperationKind = Literal["start", "stop", "observe"]
# Where the idle command (D33) is in the current idle period.
IdleCommandState = Literal["waiting", "running", "done", "failed"]
LifecycleErrorKind = Literal[
    "no_driver",
    "state_unknown",
    "closed",
    "reconfigured",
    "unknown_node",  # not one of the service's `nodes:` (D40)
    "node_in_use",  # the node can only change while the service is down
    "bad_argument",  # not one of its `arguments:`, or not a value for it (D41)
    "arguments_in_use",  # as `node_in_use`
    "no_choose",  # no `choose` command that could decide (D43)
    "start_cancelled",  # a stop ended the start (D42)
]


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
        # The failed operation's error, for `start_failed` and `start_cooldown`
        # (kind, exit code).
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
    # A forced stop past its drain: sockets opened from now on are cut at once.
    cutting: bool = False
    # A stop that moves the service (D40) or changes its arguments (D41): what
    # to use once it is down.
    choice: Choice = field(default_factory=Choice)
    # A start: a stop took over and cancelled it (D42). "stop": whoever waits
    # on the start is refused; "restart": they wait for the next one.
    cancelled_by: Literal["stop", "restart"] | None = None
    # A start: the driver's start returned, so the launch is complete.
    launched: bool = False
    # A stop: the start it cancelled, whose task it waits for first.
    cancels: "_Operation | None" = None


_OpBody = Callable[[_Operation], Coroutine[Any, Any, None]]


class Lease:
    """A request's claim on the service. Release exactly once (sync, idempotent),
    from the proxy's `finally`, possibly in a cancelled scope."""

    __slots__ = ("_lifecycle", "_released", "_socket")

    def __init__(self, lifecycle: "ServiceLifecycle"):
        # Bound to the granting instance: a hot-swapped instance can't be
        # decremented by an old lease (D19).
        self._lifecycle = lifecycle
        self._released = False
        self._socket = False

    def open_socket(self, cut: Callable[[], None]) -> None:
        """Mark this lease as an open websocket. `cut` is called (sync) if a
        forced stop goes ahead while the socket is open: it must end the
        session, which then releases the lease as usual."""
        if self._released or self._socket:
            return
        self._socket = True
        self._lifecycle._socket_opened(self, cut)

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        if self._socket:
            self._lifecycle._socket_closed(self)
        self._lifecycle._release()

    def __enter__(self) -> "Lease":
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


class ServiceLifecycle:
    def __init__(
        self,
        definition: Callable[[], Service],
        driver: Driver,
        health: HealthCheck,
        *,
        on_change: Callable[[], None] | None = None,
        on_operation: Callable[[OperationRecord], None] | None = None,
        nodes: ServiceNodes | None = None,
        arguments: ServiceArguments | None = None,
        options: ServiceOptions | None = None,
        backoff_base_s: float = BACKOFF_BASE_S,
        backoff_cap_s: float = BACKOFF_CAP_S,
    ):
        # The instance's current definition (D19), read whenever it acts: a
        # tuning edit applies to the next decision without touching state.
        self._definition = definition
        self._driver = driver
        self._health = health
        self._on_change = on_change
        self._on_operation = on_operation
        self._nodes = nodes
        self._arguments = arguments
        self._options = options
        self._backoff_base_s = backoff_base_s
        self._backoff_cap_s = backoff_cap_s

        self._managed = driver.manages_lifecycle
        self._lock = asyncio.Lock()
        self._activity = ServiceActivity()
        # Open websockets' `cut` callbacks, by lease (see `Lease.open_socket`).
        self._sockets: dict[Lease, Callable[[], None]] = {}
        self._state = LifecycleState.UNKNOWN
        self._state_since = time.monotonic()
        # Bumped on every state change; an observation only applies if nothing
        # moved the state while it ran.
        self._generation = 0
        self._waiting = 0
        self._op: _Operation | None = None
        # The idle command (D33): its task while it runs, and the activity time
        # of the idle period it last ran for (once per period).
        self._idle_task: asyncio.Task | None = None
        self._idle_ran_for: float | None = None
        self._idle_failed = False
        self._last_observation: ObserveResult | None = None
        self._last_error: OperationError | None = None
        self._ready_assumed = False
        # What Hestia still owes a `failed` service; only the idle monitor
        # acts on it. "stop": the last look saw the process up but not ready
        # (cleanup, `stop_if_idle`). "look": a start that may still take
        # effect failed and the look saw it down (`recheck_if_due`). Kept
        # across a retry that fails without a look and across a stop (the
        # service is then `cold` owing a look); replaced by `ready`, any
        # other `cold` or a look.
        self._owed: Literal["stop", "look"] | None = None
        # When the state became, or was last looked at as, `unknown`, or
        # when a look became owed (`recheck_if_due`).
        self._recheck_from = time.monotonic()
        # No look before this: a start that may still take effect has its
        # whole start timeout (as it was when it failed) to come up.
        self._look_not_before = 0.0
        self._failures = 0
        self._cooldown_until = 0.0
        # Kept off (D34): requests may use the service while it's `ready` but
        # never start it. Cleared by a manual start or `resume`.
        self._held = False
        # The last start was ended by a stop (D42), and none has begun since.
        self._start_cancelled = False
        self._closed = False
        self._relinquished = False
        self._notify_pending = False
        # Records built but not yet handed to `on_operation` (`_record`).
        self._unsent: list[OperationRecord] = []

    # --- views ---

    @property
    def service(self) -> Service:
        return self._definition()

    @property
    def state(self) -> LifecycleState:
        return self._state

    def state_for(self) -> float:
        return time.monotonic() - self._state_since

    @property
    def manages_lifecycle(self) -> bool:
        return self._managed

    @property
    def in_flight(self) -> int:
        return self._activity.in_flight

    @property
    def open_sockets(self) -> int:
        return self._activity.open_sockets

    @property
    def draining(self) -> bool:
        """A stop is waiting for leases (requests, open sockets) to end."""
        op = self._op
        return (
            op is not None
            and op.kind == "stop"
            and not op.force
            and self._activity.in_flight > 0
        )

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

    def cooldown_remaining_s(self, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        return max(0.0, self._cooldown_until - now)

    @property
    def idle_command_state(self) -> IdleCommandState:
        """`done` and `failed` last until the next activity."""
        if self._idle_task is not None:
            return "running"
        if self._idle_ran_for != self._activity.last_activity:
            return "waiting"
        return "failed" if self._idle_failed else "done"

    @property
    def held(self) -> bool:
        return self._held

    @property
    def start_cancelled(self) -> bool:
        """The last start was ended by a stop, and none has begun since: the
        starting-up page must not wake the service again by itself."""
        return self._start_cancelled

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
                raise _shutting_down()
            if self._state is LifecycleState.READY:
                return self._grant()
            # Before it counts as waiting: a client polling a held service
            # changes nothing, so it reports nothing.
            self._refuse_if_held()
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
                    raise _shutting_down()
                if time.monotonic() >= deadline:
                    # A loop stall can resume us past the deadline before the
                    # timeout fires; the bound is from arrival (D21).
                    raise TimeoutError
                if self._state is LifecycleState.READY:
                    # Same step as seeing `ready`: no stop can slip in between.
                    return self._grant()
                self._refuse_if_held()
                op = self._op or self._claim_toward_ready(
                    respect_cooldown=True, trigger="request"
                )
            await op.done.wait()
            # Judge by the operation we waited on, never by newer state.
            if op.cancelled_by == "restart":
                continue
            if op.cancelled_by == "stop":
                # Waiting on would start it again right after the stop.
                raise AdmissionError(
                    "start_cancelled",
                    f"{self.service.id!r} was stopped while it was starting",
                )
            if op.cancelled:
                # Otherwise only `aclose` cancels an operation.
                raise _shutting_down()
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

    def _refuse_if_held(self) -> None:
        """Under the lock, not `ready`: a held service is down or on its way
        there. From `unknown` a request still looks, as it may be up."""
        if self._held and (
            self._state is not LifecycleState.UNKNOWN
            and (self._op is None or self._op.kind == "stop")
        ):
            raise AdmissionError(
                "held", f"{self.service.id!r} is kept off until it is resumed"
            )

    def _claim_toward_ready(
        self, *, respect_cooldown: bool, trigger: OperationTrigger
    ) -> _Operation:
        """Under the lock, with no operation running and the state not ready:
        begin the operation that moves toward `ready`."""
        if self._closed:
            raise _shutting_down()
        if self._relinquished:
            # A config edit replaced or removed this instance. It still serves
            # leases while ready, but must never start the service with a stale
            # definition (D19). The caller retries against the new instance.
            raise AdmissionError(
                "reconfigured",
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

    def _socket_opened(self, lease: Lease, cut: Callable[[], None]) -> None:
        self._sockets[lease] = cut
        self._activity.open_sockets += 1
        self._changed()
        if self._op is not None and self._op.cutting:
            # Admitted before the stop, accepted after its cut.
            cut()

    def _socket_closed(self, lease: Lease) -> None:
        # Sync, before `_release` (which reports the change).
        if self._sockets.pop(lease, None) is not None:
            self._activity.open_sockets = max(0, self._activity.open_sockets - 1)

    def _cut_sockets(self) -> None:
        """A forced stop goes ahead: end open sockets rather than leave them
        to break when the upstream goes down."""
        for cut in list(self._sockets.values()):
            try:
                cut()
            except Exception:
                log.exception("%s: closing a websocket failed", self.service.id)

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
        an explicit start is the owner's call (D24). Ends a hold (D34)."""
        self._require_managed()
        while True:
            async with self._lock:
                self._set_held(False)
                if self._state is LifecycleState.READY:
                    return
                if self._closed:
                    raise LifecycleError("closed", "Hestia is shutting down")
                try:
                    op = self._op or self._claim_toward_ready(
                        respect_cooldown=False, trigger="manual"
                    )
                except AdmissionError as e:
                    # Shutdown or a relinquished instance (the cooldown isn't
                    # respected here).
                    kind = "reconfigured" if e.kind == "reconfigured" else "closed"
                    raise LifecycleError(kind, e.message) from None
            await op.done.wait()
            if op.cancelled_by == "stop":
                raise LifecycleError(
                    "start_cancelled",
                    f"{self.service.id!r} was stopped while it was starting",
                )
            if op.kind == "start" and not op.cancelled:
                if op.error is not None:
                    raise op.error
                return
            if op.kind == "observe" and _undecided(op):
                raise LifecycleError(
                    "state_unknown",
                    f"can't tell whether {self.service.id!r} is running",
                )

    def hold(self) -> None:
        """Keep the service off (D34): from now on no request starts it."""
        self._require_managed()
        self._set_held(True)

    def resume(self) -> None:
        """End a hold without starting: the next request may."""
        self._require_managed()
        self._set_held(False)

    def _set_held(self, held: bool) -> None:
        if held is not self._held:
            log.info("%s: %s", self.service.id, "kept off" if held else "resumed")
            self._held = held
            self._changed()

    # --- nodes (D40) and arguments (D41) ---

    @property
    def choice_locked(self) -> bool:
        """The service is, or may be about to be, up on its node with its
        arguments: they can only change by way of a stop. In `unknown` it can be moved: that is how to
        get away from a machine that no longer answers, and a start looks at
        every node first."""
        return (
            self._op is not None
            or self._state is LifecycleState.READY
            or (self._state is LifecycleState.FAILED and self._owed == "stop")
        )

    def check_choice(self, choice: Choice) -> None:
        """Raises LifecycleError if the service can't use it at all."""
        self._require_managed()
        if choice.how == "automatic" and self._options is None:
            raise LifecycleError(
                "no_choose", f"{self.service.id!r} has no choose command"
            )
        if choice.node is not None and (
            self._nodes is None or choice.node not in self._nodes.all
        ):
            raise LifecycleError(
                "unknown_node", f"{choice.node!r} is not a node of {self.service.id!r}"
            )
        if choice.arguments:
            problem = (
                f"{self.service.id!r} has no arguments"
                if self._arguments is None
                else self._arguments.problem(choice.arguments)
            )
            if problem is not None:
                raise LifecycleError("bad_argument", problem)

    def _moves(self, choice: Choice) -> bool:
        return (
            choice.node is not None
            and self._nodes is not None
            and choice.node != self._nodes.current
        )

    def changes(self, choice: Choice) -> bool:
        """Whether `choice` differs from what is in use."""
        if self._moves(choice):
            return True
        if self._arguments is None:
            return False
        now = self._arguments.values
        return any(now[name] != value for name, value in choice.arguments.items())

    async def choose(self, choice: Choice) -> None:
        """Use the node and arguments from the next start on. Raises
        LifecycleError `node_in_use` or `arguments_in_use` while the service is
        up or on its way."""
        self.check_choice(choice)
        while True:
            async with self._lock:
                op = self._op
                if op is None or op.kind != "observe":
                    if self._closed:
                        raise LifecycleError("closed", "Hestia is shutting down")
                    if self.choice_locked and self.changes(choice):
                        if self._moves(choice):
                            assert self._nodes is not None
                            raise LifecycleError(
                                "node_in_use",
                                f"{self.service.id!r} is in use on "
                                f"{self._nodes.current!r}: stop or restart it to"
                                " move it",
                            )
                        raise LifecycleError(
                            "arguments_in_use",
                            f"{self.service.id!r} is in use: stop or restart it to"
                            " change its arguments",
                        )
                    self._adopt(choice)
                    return
            await op.done.wait()

    def _adopt(self, choice: Choice) -> None:
        """Under the lock; if it `changes` anything, not `choice_locked`. What
        went wrong on another node or with other arguments says nothing about
        these: no backoff. Another node also owes nothing."""
        moves, changes = self._moves(choice), self.changes(choice)
        if (
            choice
            and choice.how != "automatic"
            and not self.choice_locked
            and self._last_error is not None
            and self._last_error.kind == "choose_failed"
        ):
            # Only the choosing failed (D43): these values weren't even tried.
            changes = True
        if choice.node is not None:
            assert self._nodes is not None
            self._nodes.use(choice.node)
        if choice.arguments:
            assert self._arguments is not None
            self._arguments.use(choice.arguments)
        if choice and self._options is not None:
            self._options.adopt(choice)
        if not changes:
            return
        self._failures = 0
        self._cooldown_until = 0.0
        self._last_error = None
        # A launch on this node that may still take effect keeps its look.
        owed = None if moves else self._owed
        if moves:
            self._look_not_before = 0.0
        if self._state is LifecycleState.FAILED:
            self._set_state(LifecycleState.COLD)
        self._owed = owed
        self._changed()

    async def stop(
        self,
        force: bool = False,
        *,
        choice: Choice | None = None,
        restarting: bool = False,
    ) -> None:
        """Stop (or join the stop in progress). Drains leases unless `force`
        (D24). Returns once `cold`; raises the stop's OperationError otherwise.
        `choice` (D40, D41): the node and arguments to use from then on, set in
        the same step in which the service is down, so no request restarts it
        with the old ones.

        A start in progress is cancelled (D42). Requests waiting on it are
        refused, unless `restarting`: they then wait for the next start.

        From `unknown` it observes first (D18); if that is still undecided the
        stop is issued anyway: stop commands are idempotent and the stop is
        confirmed by observation, so this can only make the state better known.
        """
        self._require_managed()
        choice = choice or Choice()
        self.check_choice(choice)
        # Generation at which an undecided observation was made: it only excuses
        # a stop from that same `unknown`, not a later one (D18).
        undecided_at: int | None = None
        while True:
            async with self._lock:
                op = self._op
                if op is not None and op.kind == "stop" and force and not op.force:
                    op.force = True  # escalate a draining stop
                    op.drain_wake.set()
                    self._changed()  # no longer draining
                if op is not None and op.kind == "stop":
                    op.choice = op.choice.then(choice)
                if op is not None and op.kind == "start":
                    if self._closed:
                        raise LifecycleError("closed", "Hestia is shutting down")
                    op = self._cancel_start(op, force, choice, restarting)
                if op is None:
                    state = self._state
                    if state is LifecycleState.COLD:
                        self._adopt(choice)
                        return
                    if self._closed:
                        raise LifecycleError("closed", "Hestia is shutting down")
                    if (
                        state is LifecycleState.UNKNOWN
                        and undecided_at != self._generation
                    ):
                        op = self._begin("observe", self._run_observe)
                    else:
                        op = self._claim_stop(force, trigger="manual", choice=choice)
            await op.done.wait()
            if op.kind == "stop" and not op.cancelled:
                if op.error is not None:
                    raise op.error
                return
            if op.kind == "observe" and _undecided(op):
                undecided_at = self._generation

    async def cancel_start(self) -> bool:
        """End a start in progress as a stop does (D42), for the starting-up
        page: in the step that sees it, so a service that just became `ready`
        is never stopped. False if none is running. Doesn't wait for the stop."""
        self._require_managed()
        async with self._lock:
            op = self._op
            if self._closed or op is None or op.kind != "start":
                return False
            self._cancel_start(op, False, Choice(), restarting=False)
            return True

    async def stop_if_idle(
        self, idle_timeout_s: float, now: float | None = None
    ) -> bool:
        """For the idle monitor: atomically claim a stop if the service is
        `ready` (or `failed` owing a stop), holds no leases, has
        no waiters and has been idle long enough (D8, D17)."""
        if not self._managed:
            return False
        async with self._lock:
            if (
                self._closed
                or not (
                    self._state is LifecycleState.READY
                    or (self._state is LifecycleState.FAILED and self._owed == "stop")
                )
                or self._op is not None
                or self._activity.in_flight
                # Woken waiters not yet holding their lease: not idle, and
                # stopping now would starve them.
                or self._waiting
                # Bounded by its own timeouts; the next tick tries again.
                or self._idle_task is not None
                or self._activity.idle_for(now) < idle_timeout_s
            ):
                return False
            self._claim_stop(force=False, trigger="idle")
            return True

    async def run_idle_command_if_due(self, now: float | None = None) -> bool:
        """For the idle monitor: launch the `idle_command` (D33) if the service
        is `ready`, unused (as for an idle stop) for `idle_command_after_s`,
        and it hasn't run in this idle period. Success or failure, it runs
        once per period and never moves the state or the idle clock. It isn't
        an operation: requests are served as usual while it runs."""
        service = self.service
        after = service.idle_command_after_s
        if not self._managed or service.idle_command is None or after is None:
            return False
        async with self._lock:
            if (
                self._closed
                or self._relinquished
                or self._state is not LifecycleState.READY
                or self._op is not None
                or self._activity.in_flight
                or self._waiting
                or self._idle_task is not None
                or self._idle_ran_for == self._activity.last_activity
                or self._activity.idle_for(now) < after
            ):
                return False
            self._idle_ran_for = self._activity.last_activity
            self._idle_failed = True  # until it has succeeded
            self._idle_task = asyncio.get_running_loop().create_task(
                self._run_idle_command(), name=f"hestia:{service.id}:idle"
            )
            self._changed()
            return True

    async def _run_idle_command(self) -> None:
        try:
            await self._driver.idle()
        except OperationError as e:
            # Not `last_error`: the service itself is fine. The output can hold
            # secrets, so only the exit code is logged (D16).
            code = "" if e.exit_code is None else f" (exit {e.exit_code})"
            log.warning("%s: idle command: %s%s", self.service.id, e, code)
        except Exception:
            log.exception("%s: idle command crashed", self.service.id)
        else:
            self._idle_failed = False
            log.info("%s: idle command done", self.service.id)
        finally:
            self._idle_task = None
            self._changed()

    async def look_after_exit(self, error: OperationError) -> None:
        """The driver saw the service's process end by itself (D36). While it
        is `ready` that settles the state now (a look finds it down), so the
        next request starts it again."""
        while True:
            async with self._lock:
                if self._closed or self._driver.exited() is not error:
                    return  # started again since
                op = self._op
                if op is None:
                    if self._state is LifecycleState.READY:
                        self._last_error = error
                        self._begin("observe", self._run_observe)
                    return
            await op.done.wait()  # it may not have noticed

    async def recheck_if_due(
        self, idle_timeout_s: float, now: float | None = None
    ) -> bool:
        """For the idle monitor: claim a fresh look at an `unknown` service,
        or a `failed` (or since stopped, `cold`) one owing a look, once per
        idle timeout. After a start that may still take effect, never sooner
        than the start timeout it had, so a slow handed-off launch has had
        its time (an edit since then can't shorten that). Hestia may have
        left it running (a launch or a stop no look could settle, a launch
        that came up after its look) or found it so at boot; if it turns out
        up it is then `ready` or `failed` owing a stop, and cleaned up once
        idle, without waiting for a request. Only a look leaves `unknown`
        (D18). Each look is bounded (`assess`). A service owing a look gets
        one: if it is still down, nothing more is owed."""
        if not self._managed:
            return False
        now = time.monotonic() if now is None else now
        async with self._lock:
            if (
                self._closed
                or self._relinquished
                or not (
                    self._state is LifecycleState.UNKNOWN
                    or (
                        self._state in (LifecycleState.FAILED, LifecycleState.COLD)
                        and self._owed == "look"
                    )
                )
                or self._op is not None
                or now - self._recheck_from < idle_timeout_s
                or now < self._look_not_before
            ):
                return False
            self._begin("observe", self._run_observe)
            return True

    def _claim_stop(
        self,
        force: bool,
        *,
        trigger: OperationTrigger,
        choice: Choice | None = None,
        cancels: _Operation | None = None,
    ) -> _Operation:
        # Closes admission: new requests now wait for the stop, then wake it again.
        return self._begin(
            "stop",
            self._run_stop,
            LifecycleState.STOPPING,
            force=force,
            trigger=trigger,
            choice=choice or Choice(),
            cancels=cancels,
        )

    def _cancel_start(
        self, start: _Operation, force: bool, choice: Choice, restarting: bool
    ) -> _Operation:
        """Under the lock: a stop takes over from the running start (D42)."""
        assert start.task is not None
        start.cancelled_by = "restart" if restarting else "stop"
        self._start_cancelled = not restarting
        start.task.cancel()
        # The running operation from here on: whatever the start's task still
        # does while it ends can't move the state (`_run`, `_finish_cancelled`).
        return self._claim_stop(force, trigger="manual", choice=choice, cancels=start)

    async def reconcile(self) -> ObserveResult | None:
        """Assess and adopt the result (boot, D24): ready → `ready` (the idle
        clock starts now); up but not ready → `failed` but up (the idle
        monitor stops it; no cooldown, Hestia made no start); stopped →
        `cold`; undecided → `unknown`. Joins an observation in progress;
        returns None without observing while a start/stop runs (that
        operation decides the state)."""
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
        while `ready` are still served. It never starts the service again.
        (Its reports stop at the instance's channel, which is cut with it.)"""
        self._relinquished = True

    async def aclose(self) -> None:
        """Shutdown: cancel the running operation and idle command, if any."""
        self._closed = True
        if self._idle_task is not None:
            idle = self._idle_task
            idle.cancel()
            await asyncio.wait([idle])
        op = self._op
        if op is None or op.task is None:
            return
        op.task.cancel()
        # asyncio.wait never raises the task's outcome, so only a cancellation
        # of *our* caller propagates from here.
        await asyncio.wait([op.task])
        if op.cancels is not None:
            # Already cancelled; it may still be ending its command.
            await self._start_ended(op.cancels)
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
        choice: Choice | None = None,
        cancels: _Operation | None = None,
    ) -> _Operation:
        """Under the lock: set the new state first so the next caller sees it,
        then launch the operation task. Everything the body reads is set before
        the task exists (an eager task factory runs it inline)."""
        op = _Operation(
            kind,
            force=force,
            trigger=trigger,
            choice=choice or Choice(),
            cancels=cancels,
        )
        self._op = op
        if kind == "start":
            self._start_cancelled = False
            if self._options is not None:
                self._options.begin()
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
            if op.cancelled_by is not None:
                log.exception("%s: cancelled start crashed", self.service.id)
                self._finish_cancelled(op)
                return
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
        # only the hook call is deferred (same reasons as `_changed`), unless
        # `flush_records` delivers it first.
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
            final_state=self._state,
            error=op.error,
            force=op.force,
            choice=(
                self._options.used
                if self._options is not None and op.kind == "start"
                else None
            ),
        )
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._unsent.append(rec)
        loop.call_soon(self._emit, rec)

    def flush_records(self) -> None:
        """Deliver now the records still waiting for their deferred hook call,
        in order (a config edit about to cut this instance's reports: they
        happened while it was current). Each record is delivered once."""
        while self._unsent:
            self._emit(self._unsent[0])

    def _emit(self, rec: OperationRecord) -> None:
        if not any(r is rec for r in self._unsent):
            return  # already delivered by `flush_records`
        self._unsent = [r for r in self._unsent if r is not rec]
        hook = self._on_operation
        assert hook is not None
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
        # One budget for the whole start (D21): the start command (and its wait
        # for a command slot) and then readiness. Cleanup of a start command
        # killed at the deadline and the follow-up look have their own bounds.
        deadline = time.monotonic() + self.service.start_timeout_s
        try:
            await self._driver.start(deadline)
            op.launched = True
            ready = await self._health.wait_ready(deadline)
        except OperationError as e:
            await self._start_failed(op, e)
            return
        if ready.last is not None:
            self._last_observation = ready.last
        if not ready.ok:
            await self._start_failed(
                op,
                ready.error
                or OperationError(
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
        look: Assessment | None = None
        if _may_have_launched(error):
            # A timed-out or killed start may have half-happened, or just been
            # slow: look once (D20). Only readiness may let requests in (D22).
            look = await self._health.assess()
            if look.ready:
                # Ready, only late: the start reached its goal and succeeds.
                # Waiters with time left get a lease, the record says `ok`,
                # no cooldown; `last_error` keeps what went wrong.
                async with self._lock:
                    self._last_observation = look.observation
                    self._last_error = error
                    self._ready_assumed = look.assumed
                    self._enter_ready()
                return
        async with self._lock:
            op.error = self._last_error = error
            self._back_off()
            if look is not None:
                self._settle(look, failed_start=True)
                now = time.monotonic()
                seen_down = look.observation.state is Observation.STOPPED
                if self._state is LifecycleState.FAILED and seen_down:
                    # Seen down, but the launch may still take effect (a
                    # handed-off start, a launcher killed after it acted).
                    self._owed = "look"
                    self._recheck_from = now
                if self._owed == "look" or self._state is LifecycleState.UNKNOWN:
                    # The next look waits out the start timeout the launch
                    # had, whatever an edit sets later.
                    self._look_not_before = now + self.service.start_timeout_s
                return
            # No look: the command failed outright, or never ran (no slot or
            # no time before the deadline). What was known before the start
            # still holds, including a stop or a look owed: a failed retry
            # must not drop that.
            self._set_state(LifecycleState.FAILED)
            if self._owed == "stop":
                # Its idle clock starts at the failure, not the last request.
                self._activity.last_activity = time.monotonic()

    def _settle(self, look: Assessment, *, failed_start: bool = False) -> None:
        """Under the lock: adopt an assessment. Ready → `ready`. Up but not
        ready → `failed` owing a stop (no lease; the idle monitor stops it
        once idle for idle_timeout_s from now, a request after any cooldown
        runs the start again instead). Down → `cold`, or `failed` (nothing
        owed) after a failed start. Undecided → `unknown`."""
        self._last_observation = look.observation
        seen = look.observation.state
        if look.ready:
            if self._state is not LifecycleState.READY:
                self._ready_assumed = look.assumed
                self._enter_ready()
        elif seen is Observation.RUNNING:
            self._set_state(LifecycleState.FAILED)
            self._owed = "stop"
            self._activity.last_activity = time.monotonic()
        elif seen is Observation.STOPPED:
            self._owed = None
            self._set_state(
                LifecycleState.FAILED if failed_start else LifecycleState.COLD
            )
        else:
            self._set_state(LifecycleState.UNKNOWN)

    def _back_off(self) -> None:
        self._failures += 1
        # Exponent clamped: 2**1024 overflows a float long before the cap applies.
        exponent = min(self._failures - 1, 32)
        delay = min(self._backoff_base_s * 2.0**exponent, self._backoff_cap_s)
        self._cooldown_until = time.monotonic() + delay

    def _enter_ready(self) -> None:
        self._failures = 0
        self._cooldown_until = 0.0
        # Whatever a failed launch did, it is settled: a later `unknown`
        # waits one idle timeout, not that launch's start timeout.
        self._look_not_before = 0.0
        # The idle clock starts now, not at the last request before the start.
        self._activity.last_activity = time.monotonic()
        self._set_state(LifecycleState.READY)

    async def _run_stop(self, op: _Operation) -> None:
        # A look owed to a launch that may still take effect: seeing the
        # service down now doesn't settle it, so a stop that ends `cold`
        # keeps it.
        if op.cancels is not None:
            await self._start_ended(op.cancels)
            if not op.cancels.launched:
                # Its command was cut short: the launch may still take effect,
                # after the stop below has found nothing to stop.
                self._owed = "look"
                self._recheck_from = time.monotonic()
                self._look_not_before = (
                    self._recheck_from + self.service.start_timeout_s
                )
        look_owed = self._owed == "look"
        while not op.force and self._activity.in_flight > 0:
            op.drain_wake.clear()
            await op.drain_wake.wait()
        if op.force:
            op.cutting = True
            self._cut_sockets()
        try:
            await self._driver.stop()
        except OperationError as e:
            # Did it stop anyway? Is it still ready? Only a look can say: a
            # service still up is `ready` only if readiness passes, else
            # `failed` but up, for the idle monitor to try again later.
            look = await self._health.assess()
            async with self._lock:
                self._last_error = e
                if look.observation.state is not Observation.STOPPED:
                    op.error = e
                self._settle(look)
                self._cold_keeps_look(look_owed)
                self._adopt_if_down(op)
            return
        obs = await self._health.confirm_stopped(self.service.stop_confirm_s)
        self._last_observation = obs
        async with self._lock:
            if obs.state is Observation.STOPPED:
                self._last_error = None
                self._set_state(LifecycleState.COLD)
                self._cold_keeps_look(look_owed)
                self._adopt_if_down(op)
                return
            op.error = self._last_error = OperationError(
                "stop_unconfirmed",
                f"stop exited 0 but {self.service.id!r} was not observed stopped "
                f"within {self.service.stop_confirm_s:g}s (last: {obs.state})",
            )
            # Not `ready` on a running observation: the next look (a request,
            # a control action or `recheck_if_due`) assesses readiness.
            self._set_state(LifecycleState.UNKNOWN)

    async def _start_ended(self, start: _Operation) -> None:
        """Wait until a cancelled start has ended its command."""
        assert start.task is not None
        await asyncio.wait([start.task])
        if not start.done.is_set():
            # Cancelled before its first step: its own cleanup never ran.
            self._finish_cancelled(start)

    def _cold_keeps_look(self, look_owed: bool) -> None:
        # Under the lock, after a stop settled: `cold` drops what was owed,
        # but not a look owed before the stop (`_recheck_from` and the start
        # timeout floor still date from the failed start).
        if look_owed and self._state is LifecycleState.COLD:
            self._owed = "look"

    def _adopt_if_down(self, op: _Operation) -> None:
        if self._state is LifecycleState.COLD:
            self._adopt(op.choice)

    async def _run_observe(self, op: _Operation) -> None:
        generation = self._generation
        # The owed look after a failed start (`recheck_if_due`): seen down,
        # the start failed after all; it stays `failed`.
        failed = self._state is LifecycleState.FAILED
        look = await self._health.assess()
        async with self._lock:
            op.observation = self._last_observation = look.observation
            if self._generation != generation:
                return  # something else moved the state meanwhile; it wins
            self._settle(look, failed_start=failed)
            if self._state is LifecycleState.UNKNOWN:
                self._recheck_from = time.monotonic()

    # --- change notification ---

    def _set_state(self, state: LifecycleState) -> None:
        if state is self._state:
            return
        log.info("%s: %s -> %s", self.service.id, self._state, state)
        self._state = state
        self._state_since = time.monotonic()
        if state in (LifecycleState.READY, LifecycleState.COLD):
            self._owed = None  # ready, or seen down: nothing owed
        elif state is LifecycleState.UNKNOWN:
            self._owed = None  # the `unknown` recheck takes over
            self._recheck_from = time.monotonic()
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


def _shutting_down() -> AdmissionError:
    return AdmissionError("shutting_down", "Hestia is shutting down")


def _may_have_launched(error: OperationError) -> bool:
    """A failed start whose command may have done its work: it timed out, or
    was killed by a signal (a negative exit code), or the launch succeeded
    and readiness ran out. Not one that never ran or exited with an error."""
    if error.spawned is False:
        return False
    if error.kind in ("command_timeout", "request_timeout", "start_timeout"):
        return True
    return (
        error.kind == "command_failed"
        and error.exit_code is not None
        and error.exit_code < 0
    )


def _undecided(op: _Operation) -> bool:
    return op.observation is None or op.observation.state is Observation.UNKNOWN
