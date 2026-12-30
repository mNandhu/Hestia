"""Service instance: one Service's driver, health check and lifecycle (D19).

Everything per-service that lives for the life of a definition hangs off the
instance, never off the service id, so a config edit can swap an instance
(`InstanceSet.reconfigure`) without an old lease or operation touching the new
one.

The instance holds the one current `Service` definition. Its driver, health
check and lifecycle read it (`definition()`) whenever they act, so a tuning
edit (`rebind`) is a single assignment, and a relinquished instance keeps
reading its own definition. Each definition the instance takes comes with a
fresh `binding` token: a look or a queued update compares it to tell whether
the definition it started under is still the current one (the `Service`
object can't tell: re-applying a registry hands back the same object).

What the instance reports under its id (state changes, finished operations,
proxied requests) goes through its one `ReportChannel`, which `relinquish`
cuts.
"""

import asyncio
import os
import ssl
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from hestia.core.http import upstream_client
from hestia.services.command_runner import CommandRunner, find_missing_executable
from hestia.services.driver_base import Driver, NoneDriver, OperationError
from hestia.services.driver_command import CommandDriver, command_env
from hestia.services.driver_docker import DockerDriver
from hestia.services.driver_http import HttpDriver
from hestia.services.driver_process import ProcessDriver, ProcessTable
from hestia.services.driver_waking import WakingDriver
from hestia.services.health_check import ServiceHealth
from hestia.services.history import OperationRecord
from hestia.services.lifecycle_service import ServiceLifecycle
from hestia.services.registry import Service, upstream_ssl
from hestia.services.service_arguments import ServiceArguments
from hestia.services.service_nodes import NodeDriver, ServiceNodes, locate
from hestia.services.service_options import ChoosingDriver, ServiceOptions
from hestia.services.upstream_tunnel import Tunnel

# A finished proxied request: status sent (0 before headers), error kind, duration.
RequestReport = Callable[[int, str | None, float], None]


class ReportChannel:
    """The one path by which an instance speaks for its service id (D19): its
    lifecycle's state changes (`changed`), its finished starts and stops
    (`operation`) and its proxied requests (`request`).

    The instance set opens one per instance it builds and cuts it when it
    relinquishes the instance: from then on a request or operation still
    finishing on the old instance reports nothing, so only the id's current
    instance speaks for it. The cut is checked when a report is delivered, so
    a change queued before the cut and delivered after it is dropped too. An
    operation that ended before the cut is not: `relinquish` delivers its
    record first.

    With no sinks (the default) it reports nothing: an instance built outside
    an instance set."""

    def __init__(
        self,
        *,
        changed: Callable[[], None] | None = None,
        operation: Callable[[OperationRecord], None] | None = None,
        request: RequestReport | None = None,
    ):
        self._changed = changed
        self._operation = operation
        self._request = request
        self._open = True

    @property
    def is_open(self) -> bool:
        return self._open

    def cut(self) -> None:
        self._open = False

    def changed(self) -> None:
        if self._open and self._changed is not None:
            self._changed()

    def operation(self, rec: OperationRecord) -> None:
        if self._open and self._operation is not None:
            self._operation(rec)

    def request(self, status: int, error_kind: str | None, duration_s: float) -> None:
        if self._open and self._request is not None:
            self._request(status, error_kind, duration_s)


@dataclass(frozen=True)
class Problem:
    """A config problem found without running anything (P2.17), e.g. a
    command's executable missing from PATH."""

    kind: str
    purpose: str  # choose / start / stop / status / idle / run / tunnel
    message: str
    hint: str | None = None


def command_problems(driver: CommandDriver) -> tuple[Problem, ...]:
    return tuple(
        Problem(error.kind, purpose, str(error), error.hint)
        for purpose, error in driver.missing_executables()
    )


@dataclass(eq=False)
class Upstream:
    """How an instance reaches its upstream (D30): the HTTP client (its own
    when the service pins a CA with `tls_ca`, else the shared one), the TLS
    context for websocket hops, and the tunnel, if any. `tls_ca` and `tunnel`
    are lifecycle-key fields, so this is fixed for the instance's life."""

    client: httpx.AsyncClient
    tls_context: ssl.SSLContext | None = None
    tunnel: Tunnel | None = None
    owns_client: bool = False

    async def ready(self, timeout_s: float) -> None:
        """Wait (at most `timeout_s`) for the tunnel's local end. A request
        then connects anyway: a tunnel still down fails it as unreachable."""
        if self.tunnel is not None:
            await self.tunnel.wait_up(timeout_s)

    async def aclose(self) -> None:
        if self.owns_client:
            await self.client.aclose()


def build_upstream(
    service: Service,
    client: httpx.AsyncClient,
    *,
    cwd: Path,
    environ: Mapping[str, str],
    on_change: Callable[[], None] | None = None,
) -> Upstream:
    """`on_change` is called when the tunnel comes up, goes down or fails
    differently. No side effects: the tunnel runs once the runtime starts it."""
    context = upstream_ssl(service.tls_ca) if service.tls_ca is not None else None
    tunnel = None
    if service.tunnel is not None:
        parts = urlsplit(service.upstream_base)
        assert parts.hostname is not None
        tunnel = Tunnel(
            service.id,
            service.tunnel,
            env=command_env(service, environ),
            cwd=cwd,
            host=parts.hostname,
            port=parts.port or (443 if parts.scheme == "https" else 80),
            on_change=on_change,
        )
    if context is None:
        return Upstream(client, tunnel=tunnel)
    return Upstream(upstream_client(verify=context), context, tunnel, owns_client=True)


@dataclass(eq=False)
class ServiceInstance:
    service: Service
    driver: Driver
    health: ServiceHealth
    lifecycle: ServiceLifecycle
    upstream: Upstream
    reports: ReportChannel = field(default_factory=ReportChannel)
    problems: tuple[Problem, ...] = ()
    # The machines it can run on and the one in use (D40), if it has `nodes:`.
    nodes: ServiceNodes | None = None
    # The values chosen for its commands (D41), if it has `arguments:`.
    arguments: ServiceArguments | None = None
    # Its `choose` command (D43), if it has one.
    options: ServiceOptions | None = None
    # Control actions (start/stop/restart) accepted for this instance and not
    # yet finished. Taken synchronously when the route accepts the action, so
    # a config edit sees the instance as busy before its operation is claimed.
    reservations: int = 0
    # Restarts in their stop phase: a draining stop is shown as the restart's.
    restarting: int = 0
    # Identifies the current definition: replaced by every `rebind`, unique
    # to this instance. Compared by identity.
    binding: object = field(default_factory=object)

    def command_values(self) -> dict[str, str]:
        """What `{name}` stands for in its commands now (D40, D41)."""
        return _command_values(self.nodes, self.arguments)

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
        self.binding = object()

    def relinquish(self) -> None:
        """A config edit replaced or removed this instance (D19). Leases
        already granted finish here, but it no longer speaks for its id (its
        report channel is cut) and never starts the service again. Records of
        operations that already ended, still waiting for their deferred
        delivery, go out first: they happened while it was current."""
        self.lifecycle.flush_records()
        self.reports.cut()
        self.lifecycle.relinquish()


def build_instance(
    service: Service,
    client: httpx.AsyncClient,
    runner: CommandRunner,
    *,
    cwd: Path,
    environ: Mapping[str, str] = os.environ,
    processes: ProcessTable | None = None,
    reports: ReportChannel | None = None,
    node: str | None = None,
    node_chosen: Callable[[str], None] = lambda node: None,
    argument_values: Mapping[str, str] | None = None,
    arguments_chosen: Callable[[Mapping[str, str]], None] = lambda values: None,
    pinned: bool = False,
    pin_changed: Callable[[bool], None] = lambda pinned: None,
) -> ServiceInstance:
    """`node`: the one chosen earlier, if any; `node_chosen` is told when
    another one is in use from now on (D40). `argument_values` and
    `arguments_chosen` are the same for its arguments (D41), `pinned` and
    `pin_changed` for whether they stand against its `choose` command (D43). The
    lifecycle reports through `reports`: state, counter and operation
    changes (deferred, coalesced) and each finished start or stop (deferred)."""
    reports = reports or ReportChannel()
    inst: ServiceInstance | None = None

    def definition() -> Service:
        # The instance's current definition; the one built from until it exists.
        return service if inst is None else inst.service

    def binding() -> object:
        return service if inst is None else inst.binding

    nodes: ServiceNodes | None = None
    find_node: Callable[[float], Awaitable[object]] | None = None
    if service.nodes:

        def chosen(name: str) -> None:
            if reports.is_open:  # a replaced instance has no say any more
                node_chosen(name)
            reports.changed()

        nodes = ServiceNodes(service.id, service.nodes, node, chosen)

    arguments: ServiceArguments | None = None
    if service.arguments:

        def set_to(values: Mapping[str, str]) -> None:
            if reports.is_open:
                arguments_chosen(values)
            reports.changed()

        arguments = ServiceArguments(
            service.id, service.arguments, argument_values, set_to
        )

    options: ServiceOptions | None = None
    driver: Driver
    problems: tuple[Problem, ...] = ()
    if service.has_driver:
        # Every driver runs the service's commands (`idle_command`, for one).
        commands = CommandDriver(
            definition,
            runner,
            cwd=cwd,
            environ=environ,
            values=lambda: _command_values(nodes, arguments),
        )
        problems = command_problems(commands)
        driver = commands
        if service.driver == "docker":
            driver = DockerDriver(definition, commands)
        elif service.driver == "http":
            driver = HttpDriver(definition, commands, environ=environ)
        elif service.driver == "process":

            def exited(error: OperationError) -> None:
                assert inst is not None  # nothing runs before the build returns
                look = asyncio.ensure_future(inst.lifecycle.look_after_exit(error))
                looks.add(look)
                look.add_done_callback(looks.discard)

            looks: set[asyncio.Future] = set()
            driver = ProcessDriver(
                definition,
                commands,
                processes or ProcessTable(),
                cwd=cwd,
                environ=environ,
                on_exit=exited,
            )
        if service.choose is not None:

            def set_pinned(now: bool) -> None:
                if reports.is_open:
                    pin_changed(now)
                reports.changed()

            options = ServiceOptions(
                service.id,
                commands,
                nodes,
                arguments,
                pinned=pinned and _keeps_pin(service, node, argument_values or {}),
                pin_changed=set_pinned,
            )
            if nodes is None:
                driver = ChoosingDriver(options, driver)
        if nodes is not None:
            driver = NodeDriver(
                nodes, commands, options.choose if options is not None else None
            )
            find_node = partial(_locate, nodes, commands)
        if service.wake_on_lan is not None:
            driver = WakingDriver(definition, driver)
    else:
        driver = NoneDriver()
    if service.tunnel is not None and (
        error := find_missing_executable(
            service.tunnel, command_env(service, environ), cwd
        )
    ):
        problems += (Problem(error.kind, "tunnel", str(error), error.hint),)
    upstream = build_upstream(
        service, client, cwd=cwd, environ=environ, on_change=reports.changed
    )
    health = ServiceHealth(
        definition,
        upstream.client,
        driver,
        binding=binding,
        upstream_ready=upstream.ready if upstream.tunnel is not None else None,
        locate=find_node,
    )
    inst = ServiceInstance(
        service=service,
        driver=driver,
        health=health,
        upstream=upstream,
        lifecycle=ServiceLifecycle(
            definition,
            driver,
            health,
            on_change=reports.changed,
            on_operation=reports.operation,
            nodes=nodes,
            arguments=arguments,
            options=options,
        ),
        reports=reports,
        problems=problems,
        nodes=nodes,
        arguments=arguments,
        options=options,
    )
    return inst


def _keeps_pin(service: Service, node: str | None, values: Mapping[str, str]) -> bool:
    """What its owner pinned (D43) is still possible: an edit that took it
    away must not leave the service pinned to a default nobody chose."""
    return (node is None or node in service.nodes) and all(
        service.arguments[n].allows(v)
        for n, v in values.items()
        if n in service.arguments
    )


def _command_values(
    nodes: ServiceNodes | None, arguments: ServiceArguments | None
) -> dict[str, str]:
    values = {} if arguments is None else arguments.values
    if nodes is not None:
        values["node"] = nodes.current
    return values


async def _locate(nodes: ServiceNodes, commands: CommandDriver, deadline: float):
    await locate(nodes, commands, deadline)
