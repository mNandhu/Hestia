"""Service instance: one Service's driver, health check and lifecycle (D19).

Everything per-service that lives for the life of a definition hangs off the
instance, never off the service id, so a reload (phase 3) can swap an instance
without an old lease or operation touching the new one.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx

from hestia.services.command_runner import CommandRunner
from hestia.services.driver_base import Driver, NoneDriver
from hestia.services.driver_command import CommandDriver
from hestia.services.health_check import ServiceHealth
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


@dataclass(eq=False)
class ServiceInstance:
    service: Service
    driver: Driver
    health: ServiceHealth
    lifecycle: ServiceLifecycle
    problems: tuple[Problem, ...] = ()


def build_instance(
    service: Service,
    client: httpx.AsyncClient,
    runner: CommandRunner,
    *,
    cwd: Path,
    environ: Mapping[str, str] = os.environ,
) -> ServiceInstance:
    driver: Driver
    problems: tuple[Problem, ...] = ()
    if service.driver == "command":
        command = CommandDriver(service, runner, cwd=cwd, environ=environ)
        problems = tuple(
            Problem(e.kind, purpose, str(e), e.hint)
            for purpose, e in command.missing_executables()
        )
        driver = command
    else:
        driver = NoneDriver()
    health = ServiceHealth(service, client, driver)
    return ServiceInstance(
        service=service,
        driver=driver,
        health=health,
        lifecycle=ServiceLifecycle(service, driver, health),
        problems=problems,
    )
