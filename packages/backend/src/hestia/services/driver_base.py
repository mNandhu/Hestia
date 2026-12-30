"""Contracts between the lifecycle, drivers and health checks.

The lifecycle (`lifecycle_service.py`) only talks to these two interfaces:

- `Driver` *initiates* start/stop (D9) and may answer a `status` question.
- `HealthCheck` observes the service (D18), decides readiness (D22) and
  confirms a stop (D11).

Implementations: `NoneDriver` here; `CommandDriver` in `driver_command.py`;
`DockerDriver`, `ProcessDriver` and `HttpDriver` in their own `driver_*.py`;
`WakingDriver` (wake-on-LAN, around any of them) in `driver_waking.py`;
`ServiceHealth` in `health_check.py`. Tests use in-memory fakes of both.
"""

import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal, Protocol


class Observation(StrEnum):
    """One look at whether a service is up (D18). Only definite answers count."""

    RUNNING = "running"
    STOPPED = "stopped"
    UNKNOWN = "unknown"


ObservationSource = Literal["http", "tcp", "status"]


@dataclass(frozen=True)
class ObserveResult:
    state: Observation
    source: ObservationSource
    # Short human-readable reason, e.g. "connection refused", "HTTP 503", "exit 255".
    detail: str | None = None
    status_code: int | None = None
    exit_code: int | None = None
    latency_ms: float | None = None
    # `unknown` because nothing answered at all (a timeout, no route to the
    # host): what a machine that is asleep looks like (D38).
    no_answer: bool = False
    at: float = field(default_factory=time.monotonic)


OperationErrorKind = Literal[
    # command runner (D20)
    "executable_not_found",
    "exec_failed",
    "command_failed",
    "command_timeout",
    # docker and http drivers (D36, D37)
    "request_failed",  # refused, or answered with an error
    "request_timeout",  # sent, but no answer in time
    "container_not_found",
    # process driver (D36)
    "process_exited",  # ended by itself
    # wake-on-LAN (D38)
    "machine_unreachable",
    # the `choose` command (D43): failed, or printed something unusable
    "choose_failed",
    # lifecycle
    "start_timeout",  # readiness didn't pass within start_timeout_s
    "stop_unconfirmed",  # stop exited 0 but `stopped` wasn't observed (D11)
]


class OperationError(Exception):
    """A start/stop/status attempt failed. `str(e)` is safe for unauthenticated
    views; `output_tail` is not (D16) and goes only to authenticated ones."""

    def __init__(
        self,
        kind: OperationErrorKind,
        message: str,
        *,
        exit_code: int | None = None,
        output_tail: str | None = None,
        hint: str | None = None,
        spawned: bool | None = None,
        reason: str | None = None,
    ):
        super().__init__(message)
        self.kind = kind
        self.exit_code = exit_code
        self.output_tail = output_tail
        # Fix suggestion, e.g. how to install a missing executable (D13).
        self.hint = hint
        # False: the command never ran (no slot or no time before the
        # deadline, executable missing, spawn failed), so it changed nothing.
        # None: not known, or not a command error.
        self.spawned = spawned
        # Why, in the words of the owner's `choose` command (D43): like
        # `output_tail`, only for authenticated views.
        self.reason = reason


class Driver(Protocol):
    """How a service is started and stopped. Methods never wait for readiness."""

    @property
    def manages_lifecycle(self) -> bool:
        """False for `none`: Hestia never starts/stops it, never waits on it."""
        ...

    async def start(self, deadline: float) -> None:
        """Launch the service and return, by `deadline` (`time.monotonic()`,
        the start budget): past it the launch is abandoned with a
        `command_timeout`. Raises OperationError."""
        ...

    async def stop(self) -> None:
        """Ask the service to stop and return. Raises OperationError."""
        ...

    async def idle(self) -> None:
        """Run the service's `idle_command` (D33). Raises OperationError."""
        ...

    async def status(self, deadline: float | None = None) -> ObserveResult | None:
        """Run the `status` command if there is one, else None. `deadline`
        (`time.monotonic()`) bounds the wait for a command slot and the run.
        Never raises: failures to run it are an `unknown` observation."""
        ...

    def exited(self) -> OperationError | None:
        """Why the service just started is certainly down again, if the driver
        knows: a start then fails at once instead of waiting for readiness."""
        ...

    async def aclose(self) -> None:
        """The instance is done (removed, replaced or shutdown). Only a driver
        that owns the service's process ends it. Idempotent."""
        ...


@dataclass(frozen=True)
class Assessment:
    """One combined look outside a start's readiness wait (D22): the
    readiness mode, then liveness if readiness did not pass."""

    # The readiness mode passed: the service may be `ready`. For mode `none`:
    # liveness passed (readiness itself is assumed).
    ready: bool
    # The decisive look: the readiness look if it passed, else the liveness
    # look. `observation.state` says whether the process is up at all.
    observation: ObserveResult
    # Readiness mode `none`: nothing beyond liveness was checked.
    assumed: bool = False


@dataclass(frozen=True)
class ReadyResult:
    ok: bool
    # True when readiness mode is `none`: nothing was checked (shown as *assumed*).
    assumed: bool = False
    # The last observation made while waiting (None for mode `none`).
    last: ObserveResult | None = None
    # The driver saw it end meanwhile (`Driver.exited`).
    error: OperationError | None = None


class HealthCheck(Protocol):
    async def assess(self) -> Assessment:
        """Readiness, then liveness if readiness fails (D18, D22): for a start
        that ran out of time, a stop that failed, recovery from `unknown` and
        boot. Liveness is the `status` command if there is one, else a TCP
        connect, never the HTTP health path; on its own it never makes a
        service ready. Mode `none` checks liveness only (readiness assumed).
        One deadline bounds the whole look, command slot waits included, and
        a definition edit meanwhile repeats it. Never raises."""
        ...

    async def wait_ready(self, deadline: float) -> ReadyResult:
        """Poll the readiness mode (D22) until it passes or `time.monotonic()`
        reaches `deadline`. Mode `none` passes (assumed) unless the deadline
        has already passed. Never raises; cancellation propagates."""
        ...

    async def confirm_stopped(self, timeout_s: float) -> ObserveResult:
        """Poll until `stopped` is observed or timeout; returns the last
        observation (D11). Never raises; cancellation propagates."""
        ...


def remaining(deadline: float) -> float:
    """Seconds until a `time.monotonic()` deadline, at least 0."""
    return max(0.0, deadline - time.monotonic())


class DriverDefaults:
    """For drivers that don't own the service's process."""

    manages_lifecycle = True

    def exited(self) -> OperationError | None:
        return None

    async def aclose(self) -> None:
        pass


class NoneDriver(DriverDefaults):
    """`driver: none` — proxy only. Hestia never starts or stops it (D7)."""

    manages_lifecycle = False

    async def start(self, deadline: float) -> None:
        raise RuntimeError("driver 'none' cannot start a service")

    async def stop(self) -> None:
        raise RuntimeError("driver 'none' cannot stop a service")

    async def idle(self) -> None:
        raise RuntimeError("driver 'none' has no idle command")

    async def status(self, deadline: float | None = None) -> ObserveResult | None:
        return None
