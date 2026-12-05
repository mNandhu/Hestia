"""Contracts between the lifecycle, drivers and health checks (phase 2).

The lifecycle (`lifecycle_service.py`) only talks to these two interfaces:

- `Driver` *initiates* start/stop (D9) and may answer a `status` question.
- `HealthCheck` observes the service (D18), decides readiness (D22) and
  confirms a stop (D11).

Implementations: `NoneDriver` here; `CommandDriver` in `driver_command.py`;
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
    at: float = field(default_factory=time.monotonic)


OperationErrorKind = Literal[
    # command runner (D20)
    "executable_not_found",
    "exec_failed",
    "command_failed",
    "command_timeout",
    # lifecycle
    "start_timeout",  # readiness didn't pass within start_timeout_s
    "stop_unconfirmed",  # stop exited 0 but `stopped` wasn't observed (D11)
    # a control action that ended without an operation (its LifecycleError kind)
    "state_unknown",
    "reconfigured",
    "no_driver",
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
    ):
        super().__init__(message)
        self.kind = kind
        self.exit_code = exit_code
        self.output_tail = output_tail
        # Fix suggestion, e.g. how to install a missing executable (D13).
        self.hint = hint


class Driver(Protocol):
    """How a service is started and stopped. Methods never wait for readiness."""

    @property
    def manages_lifecycle(self) -> bool:
        """False for `none`: Hestia never starts/stops it, never waits on it."""
        ...

    async def start(self) -> None:
        """Launch the service and return. Raises OperationError."""
        ...

    async def stop(self) -> None:
        """Ask the service to stop and return. Raises OperationError."""
        ...

    async def status(self) -> ObserveResult | None:
        """Run the `status` command if there is one, else None. Never raises:
        failures to run it are an `unknown` observation."""
        ...


@dataclass(frozen=True)
class ReadyResult:
    ok: bool
    # True when readiness mode is `none`: nothing was checked (shown as *assumed*).
    assumed: bool = False
    # The last observation made while waiting (None for mode `none`).
    last: ObserveResult | None = None


class HealthCheck(Protocol):
    async def observe(self) -> ObserveResult:
        """One observation. Uses `status` if the driver has one, else HTTP
        (if health_path), else TCP. Never raises."""
        ...

    async def wait_ready(self, deadline: float) -> ReadyResult:
        """Poll the readiness mode (D22) until it passes or `time.monotonic()`
        reaches `deadline`. Never raises; cancellation propagates."""
        ...

    async def confirm_stopped(self, timeout_s: float) -> ObserveResult:
        """Poll until `stopped` is observed or timeout; returns the last
        observation (D11). Never raises; cancellation propagates."""
        ...


class NoneDriver:
    """`driver: none` — proxy only. Hestia never starts or stops it (D7)."""

    manages_lifecycle = False

    async def start(self) -> None:
        raise RuntimeError("driver 'none' cannot start a service")

    async def stop(self) -> None:
        raise RuntimeError("driver 'none' cannot stop a service")

    async def status(self) -> ObserveResult | None:
        return None
