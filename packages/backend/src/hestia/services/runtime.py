"""Runtime: everything one running Hestia process shares, hung off app.state.

No module-level singletons: tests build a fresh Runtime per app. Per-service
state lives on `ServiceInstance`s (D19), built in the app lifespan once the
shared upstream client exists, and torn down there too.

Also here: control actions (start/stop/restart, D23/D24) with a bounded wait,
and the instance swap that applies a config edit (D19, `plan_swap` +
`apply_swap`; the file side is `config_store.py`).
"""

import asyncio
import logging
import os
import time
from collections.abc import Coroutine, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from starlette.requests import HTTPConnection

from hestia.core.config import Settings
from hestia.services.command_runner import KILL_GRACE_S, CommandRunner
from hestia.services.driver_base import OperationError
from hestia.services.events import EventBus
from hestia.services.history import History, OperationRecord
from hestia.services.lifecycle_service import LifecycleError
from hestia.services.lifecycle_tasks import idle_monitor, reconcile_at_boot
from hestia.services.metrics import Metrics
from hestia.services.registry import Registry, Service
from hestia.services.service_instance import ServiceInstance, build_instance

log = logging.getLogger(__name__)

ControlAction = Literal["start", "stop", "restart"]

# How long a control route waits for a drained stop's leases before answering
# 202 `pending` (the stop itself keeps draining as long as it takes: a long
# LLM stream is never cut by a non-forced stop).
DRAIN_WAIT_S = 30.0
# Slack on top of an operation's own timeouts: the kill grace of a timed-out
# command, plus a second. A follow-up observation after a failed step can take
# longer (a `status` command); past the bound the route answers `pending`.
CONTROL_MARGIN_S = KILL_GRACE_S + 1.0


class UnknownServiceError(LookupError):
    def __init__(self, service_id: str):
        super().__init__(f"unknown service {service_id!r}")
        self.service_id = service_id


class ServiceBusyError(Exception):
    """A config edit would replace or remove services that are in use (D19):
    lifecycle fields changed while it holds leases, waiters, an operation or a
    pending control action; removed while an operation or control action
    runs; or re-added while its removed instance still serves requests.
    Nothing was changed."""

    def __init__(self, ids: list[str]):
        super().__init__("services in use: " + ", ".join(ids))
        self.ids = ids


@dataclass(frozen=True)
class ControlResult:
    ok: bool
    # The wait bound passed; the operation goes on, its result comes as SSE
    # `operation.finished`.
    pending: bool
    error: OperationError | None
    duration_s: float
    instance: ServiceInstance  # the service's instance after the action


@dataclass(frozen=True)
class SwapPlan:
    """What applying `registry` does to the running instances. Valid only until
    the next await: `plan_swap` and `apply_swap` run in one synchronous step."""

    registry: Registry
    build: tuple[Service, ...]  # new ids, or a changed lifecycle key
    rebind: tuple[Service, ...]  # same key, other fields changed
    remove: tuple[str, ...]


@dataclass(frozen=True)
class SwapResult:
    updated: tuple[str, ...]  # built or rebound, in registry order
    removed: tuple[str, ...]


def _busy(inst: ServiceInstance) -> bool:
    lc = inst.lifecycle
    return bool(
        lc.in_flight
        or lc.waiting
        or lc.current_operation is not None
        or inst.reservations
    )


def _operating(inst: ServiceInstance) -> bool:
    """An operation runs or a control action is pending: the instance may run
    a command against its target, so it can't be removed."""
    return inst.lifecycle.current_operation is not None or bool(inst.reservations)


@dataclass
class Runtime:
    settings: Settings
    registry: Registry
    # Actual listen port when launched by the CLI, including an ephemeral bind.
    proxy_port: int | None = field(default=None, init=False)
    # Set in the app lifespan (`open`); None / empty outside it.
    client: httpx.AsyncClient | None = None
    runner: CommandRunner | None = None
    instances: dict[str, ServiceInstance] = field(default_factory=dict)
    events: EventBus = field(default_factory=EventBus)
    history: History = field(default_factory=History)
    metrics: Metrics = field(default_factory=Metrics)
    # Serializes config writes (read file → check revision → write → swap).
    config_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Set first thing in `aclose`: from then on no config write commits (the
    # instances it would swap in can't be built any more).
    closing: bool = field(default=False, init=False)
    _closed: bool = field(default=False, init=False, repr=False)
    # Control-route wait bounds (see DRAIN_WAIT_S, CONTROL_MARGIN_S).
    drain_wait_s: float = DRAIN_WAIT_S
    control_margin_s: float = CONTROL_MARGIN_S
    _environ: Mapping[str, str] = field(default_factory=lambda: os.environ)
    _tasks: set[asyncio.Task] = field(default_factory=set)
    # Relinquished instances that were still busy (requests in flight, an
    # operation): they own their target until done, and are shut down too.
    _retired: list[ServiceInstance] = field(default_factory=list)

    @property
    def environ(self) -> Mapping[str, str]:
        """Where commands' `env:` values come from (and where names must exist)."""
        return self._environ

    def instance(self, service_id: str) -> ServiceInstance | None:
        return self.instances.get(service_id)

    def _spawn(self, coro: Coroutine[Any, Any, Any], name: str) -> asyncio.Task:
        """A background task owned by the runtime: cancelled at `aclose`."""
        task = asyncio.get_running_loop().create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)
        return task

    def _task_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        # Control outcomes reach clients as results or SSE records; anything
        # else is a bug worth seeing.
        expected = (OperationError, LifecycleError, UnknownServiceError)
        if exc is not None and not isinstance(exc, expected):
            log.error("%s failed", task.get_name(), exc_info=exc)

    def build(self, service: Service) -> ServiceInstance:
        """A new instance wired to this runtime (events). Only valid after `open`."""
        assert self.client is not None and self.runner is not None
        inst = build_instance(
            service,
            self.client,
            self.runner,
            cwd=self.settings.config_path.parent,
            environ=self._environ,
            on_change=self._instance_changed,
            on_operation=self._instance_operation,
        )
        for p in inst.problems:
            log.warning("%s: %s command: %s", service.id, p.purpose, p.message)
        return inst

    def _instance_changed(self, inst: ServiceInstance) -> None:
        # A relinquished instance (removed or replaced by a config edit) may
        # still finish an operation; it must not speak for the id any more.
        if self.instances.get(inst.service.id) is inst:
            self.events.publish("service.updated", inst.service.id)

    def _instance_operation(self, inst: ServiceInstance, rec: OperationRecord) -> None:
        if self.instances.get(inst.service.id) is inst:
            self.record_operation(rec)

    def record_operation(self, rec: OperationRecord) -> None:
        """Every finished start/stop goes through here: history, metrics, SSE."""
        self.history.add_operation(rec)
        self.metrics.record_operation(rec)
        self.events.publish("operation.finished", rec.service_id, rec)

    async def open(self, client: httpx.AsyncClient) -> None:
        """Build instances, then start the idle monitor and boot reconciliation
        in the background: a hung `status` (ssh) must not delay serving."""
        self.client = client
        self.runner = CommandRunner(self.settings.max_commands)
        self.instances = {s.id: self.build(s) for s in self.registry.all()}
        self._spawn(
            idle_monitor(
                lambda: self.instances.values(), self.settings.idle_check_interval_s
            ),
            name="hestia:idle-monitor",
        )
        for inst in self.instances.values():
            self._reconcile(inst)

    def _reconcile(self, inst: ServiceInstance) -> None:
        # `none` services are never reconciled: Hestia doesn't track their
        # state, and a boot probe would be traffic nobody asked for.
        if inst.service.has_driver:
            self._spawn(
                reconcile_at_boot(inst), name=f"hestia:{inst.service.id}:reconcile"
            )

    # --- control (D23, D24) ---

    def control_bound_s(
        self, service: Service, action: ControlAction, force: bool = False
    ) -> float:
        """How long a control route waits before answering `pending`.
        start: its start_timeout_s. stop: the drain wait (none if forced),
        then the stop command and its confirmation. Plus `control_margin_s`."""
        start = service.start_timeout_s
        stop = (
            (0.0 if force else self.drain_wait_s)
            + service.command_timeout_s
            + service.stop_confirm_s
        )
        base = {"start": start, "stop": stop, "restart": stop + start}[action]
        return base + self.control_margin_s

    async def control(
        self, service_id: str, action: ControlAction, force: bool = False
    ) -> ControlResult:
        """Run a control action as a runtime-owned task and wait for it, bounded
        by `control_bound_s`. The caller going away (client disconnect) never
        cancels the action. Raises UnknownServiceError, LifecycleError
        (`no_driver`, `state_unknown`, `closed`); an OperationError is a
        result (`ok=False`), not an exception."""
        inst = self._managed(service_id)
        t0 = time.monotonic()
        # No await between the lookup, the reservation and the spawn: from
        # now until the action ends a config edit sees `inst` as busy.
        inst.reservations += 1
        task = self._spawn(
            self._run_control(inst, action, force),
            name=f"hestia:{service_id}:control-{action}",
        )
        done, _ = await asyncio.wait(
            {task}, timeout=self.control_bound_s(inst.service, action, force)
        )
        elapsed = time.monotonic() - t0
        if not done:
            current = self.instance(service_id) or inst
            return ControlResult(False, True, None, elapsed, current)
        try:
            inst = task.result()
        except OperationError as e:
            current = self.instance(service_id) or inst
            return ControlResult(False, False, e, elapsed, current)
        return ControlResult(True, False, None, elapsed, inst)

    def _managed(self, service_id: str) -> ServiceInstance:
        inst = self.instance(service_id)
        if inst is None:
            raise UnknownServiceError(service_id)
        if not inst.service.has_driver:
            raise LifecycleError(
                "no_driver",
                f"{service_id!r} has driver 'none': Hestia doesn't start or stop it",
            )
        return inst

    async def _run_control(
        self, inst: ServiceInstance, action: ControlAction, force: bool
    ) -> ServiceInstance:
        """Both phases of a restart act on the same instance: the reservation
        keeps it current (a config edit meanwhile gets 409)."""
        phase: Literal["start", "stop"] = "start" if action == "start" else "stop"
        started_at, t0 = time.time(), time.monotonic()
        try:
            if action in ("stop", "restart"):
                await inst.lifecycle.stop(force)
            if action in ("start", "restart"):
                phase = "start"
                started_at, t0 = time.time(), time.monotonic()
                await inst.lifecycle.start()
        except LifecycleError as e:
            # No operation record says how it ended (e.g. `state_unknown`
            # after the route already answered 202): publish one.
            if e.kind != "closed" and self.instances.get(inst.service.id) is inst:
                self.record_operation(
                    OperationRecord(
                        service_id=inst.service.id,
                        kind=phase,
                        trigger="manual",
                        started_at=started_at,
                        duration_s=time.monotonic() - t0,
                        outcome="error",
                        final_state=inst.lifecycle.state,
                        error=OperationError(e.kind, e.message),
                        force=force and phase == "stop",
                    )
                )
            raise
        finally:
            inst.reservations -= 1
        return inst

    # --- config swap (D19) ---

    def plan_swap(self, registry: Registry) -> SwapPlan:
        """Decide what applying `registry` does to each running instance.
        Raises ServiceBusyError if a lifecycle key changes on a busy instance."""
        build: list[Service] = []
        rebind: list[Service] = []
        busy: list[str] = []
        for s in registry.all():
            inst = self.instances.get(s.id)
            if inst is None:
                build.append(s)
            elif s.lifecycle_key() != inst.service.lifecycle_key():
                if _busy(inst):
                    busy.append(s.id)
                else:
                    build.append(s)
            elif s.changed_fields(inst.service):
                rebind.append(s)
        remove = tuple(sid for sid in self.instances if registry.get(sid) is None)
        # Removal leaves in-flight requests to finish on the old instance, but
        # an operation or control action would keep acting on the target.
        busy += [sid for sid in remove if _operating(self.instances[sid])]
        # A removed instance still serving requests owns its target until they
        # finish: a new instance with the same id would see no leases and could
        # idle-stop it under them.
        busy += [
            s.id
            for s in build
            if s.id not in self.instances
            and any(r.service.id == s.id for r in self._retired_busy())
        ]
        if busy:
            raise ServiceBusyError(busy)
        return SwapPlan(registry, tuple(build), tuple(rebind), remove)

    def _retired_busy(self) -> list[ServiceInstance]:
        self._retired = [i for i in self._retired if _busy(i)]
        return self._retired

    def apply_swap(self, plan: SwapPlan) -> SwapResult:
        """Synchronous, right after `plan_swap` (no await between them, so no
        request takes a lease in between). Replaced and removed instances are
        relinquished: left as they are, their in-flight requests finish on
        them, and they never start the service again."""
        built = {s.id: self.build(s) for s in plan.build}
        for s in plan.rebind:
            self.instances[s.id].rebind(s)
        old = self.instances
        self.instances = {
            s.id: built.get(s.id) or old[s.id] for s in plan.registry.all()
        }
        self.registry = plan.registry
        self._retired_busy()
        for sid, inst in old.items():
            if self.instances.get(sid) is not inst:
                inst.lifecycle.relinquish()
                if _busy(inst):
                    self._retired.append(inst)
        for inst in built.values():
            self._reconcile(inst)
        for sid in plan.remove:
            self.history.forget(sid)
            self.metrics.forget(sid)
        changed = set(built) | {s.id for s in plan.rebind}
        return SwapResult(
            updated=tuple(s.id for s in plan.registry.all() if s.id in changed),
            removed=plan.remove,
        )

    async def aclose(self) -> None:
        """Stop background tasks, cancel lifecycle operations, release pipes.
        The client itself is closed by the lifespan's `async with`.

        A config write that hasn't committed yet is refused from here on,
        before it renames anything (`closing`): `hestia serve` drains the
        management listener before the proxy's lifespan ends, so this only
        catches writes that outlived that drain."""
        self.closing = True
        if self._closed:
            return
        self._closed = True
        tasks, self._tasks = list(self._tasks), set()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Concurrently: each may wait on a command's process group being killed.
        instances = [*self.instances.values(), *self._retired]
        results = await asyncio.gather(
            *(i.lifecycle.aclose() for i in instances),
            return_exceptions=True,
        )
        for inst, r in zip(instances, results, strict=True):
            if isinstance(r, Exception):
                log.error("%s: shutdown failed: %r", inst.service.id, r)
        self.events.close()
        if self.runner is not None:
            self.runner.close()
        self.client = None


def get_runtime(conn: HTTPConnection) -> Runtime:
    """FastAPI dependency."""
    return conn.app.state.runtime
