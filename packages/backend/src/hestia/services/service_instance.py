"""Service instance: one Service's driver, health check and lifecycle (D19).

Everything per-service that lives for the life of a definition hangs off the
instance, never off the service id, so a config edit can swap an instance
(`InstanceSet.reconfigure`) without an old lease or operation touching the new
one.

The instance holds the one current `Service` definition. Its driver, health
check and lifecycle read it (`definition()`) whenever they act, so a tuning
edit (`rebind`) is a single assignment, and a relinquished instance keeps
reading its own definition.
"""

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx

from hestia.services.command_runner import CommandRunner
from hestia.services.driver_base import Driver, NoneDriver
from hestia.services.driver_command import CommandDriver
from hestia.services.health_check import ServiceHealth
from hestia.services.history import OperationRecord
from hestia.services.lifecycle_service import ServiceLifecycle
from hestia.services.registry import Service


@dataclass(frozen=True)
class Problem:
    """A config problem found without running anything (P2.17), e.g. a
    command's executable missing from PATH."""

    kind: str
    purpose: str  # start / stop / status
    message: str
    hint: str | None = None


def command_problems(driver: CommandDriver) -> tuple[Problem, ...]:
    return tuple(
        Problem(error.kind, purpose, str(error), error.hint)
        for purpose, error in driver.missing_executables()
    )


@dataclass(eq=False)
class ServiceInstance:
    service: Service
    driver: Driver
    health: ServiceHealth
    lifecycle: ServiceLifecycle
    problems: tuple[Problem, ...] = ()
    # Control actions (start/stop/restart) accepted for this instance and not
    # yet finished. Taken synchronously when the route accepts the action, so
    # a config edit sees the instance as busy before its operation is claimed.
    reservations: int = 0

    def rebind(self, service: Service) -> None:
        """Apply an edit that keeps the lifecycle key (tuning fields such as
        timeouts, idle_timeout_s, max_waiting): driver, health check and
        lifecycle read the new definition from their next step on. Leases,
        operations and activity are untouched. Synchronous: no await can
        interleave."""
        if service.id != self.service.id:
            raise ValueError("rebind can't change a service's id")
        if service.lifecycle_key() != self.service.lifecycle_key():
            raise ValueError(
                f"{service.id!r}: lifecycle fields changed; needs a new instance"
            )
        self.service = service


def build_instance(
    service: Service,
    client: httpx.AsyncClient,
    runner: CommandRunner,
    *,
    cwd: Path,
    environ: Mapping[str, str] = os.environ,
    on_change: Callable[[ServiceInstance], None] | None = None,
    on_operation: Callable[[ServiceInstance, OperationRecord], None] | None = None,
) -> ServiceInstance:
    """`on_change(instance)` runs (deferred, coalesced) after any change of the
    instance's lifecycle state, counters or operation. `on_operation(instance,
    record)` runs (deferred) once per finished start or stop."""
    inst: ServiceInstance | None = None

    def definition() -> Service:
        # The instance's current definition; the one built from until it exists.
        return service if inst is None else inst.service

    driver: Driver
    problems: tuple[Problem, ...] = ()
    if service.driver == "command":
        command = CommandDriver(definition, runner, cwd=cwd, environ=environ)
        problems = command_problems(command)
        driver = command
    else:
        driver = NoneDriver()
    health = ServiceHealth(definition, client, driver)

    def changed() -> None:
        if on_change is not None and inst is not None:
            on_change(inst)

    def operation(rec: OperationRecord) -> None:
        if on_operation is not None and inst is not None:
            on_operation(inst, rec)

    inst = ServiceInstance(
        service=service,
        driver=driver,
        health=health,
        lifecycle=ServiceLifecycle(
            definition, driver, health, on_change=changed, on_operation=operation
        ),
        problems=problems,
    )
    return inst
