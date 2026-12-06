"""Runtime: everything one running Hestia process shares, hung off app.state.

No module-level singletons: tests build a fresh Runtime per app. Per-service
state lives on `ServiceInstance`s (D19), built in the app lifespan once the
shared upstream client exists, and torn down there too.

The instances themselves belong to `InstanceSet` (`instance_set.py`), which
also applies a config edit to them (`reconfigure`; the file side is
`config_store.py`). Also here: control actions (start/stop/restart, D23/D24)
with a bounded wait.
"""

import asyncio
import logging
import os
import time
from collections.abc import Coroutine, Mapping
from dataclasses import dataclass
from typing import Any, Literal

import httpx
from starlette.requests import HTTPConnection

from hestia.core.config import Settings
from hestia.services.command_runner import KILL_GRACE_S, CommandRunner
from hestia.services.driver_base import OperationError
from hestia.services.events import EventBus
from hestia.services.history import History, OperationRecord
from hestia.services.instance_set import InstanceSet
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


@dataclass(frozen=True)
class ControlResult:
    ok: bool
    # The wait bound passed; the operation goes on, its result comes as SSE
    # `operation.finished`.
    pending: bool
    error: OperationError | None
    duration_s: float
    instance: ServiceInstance  # the service's instance after the action


class Runtime:
    def __init__(self, settings: Settings, registry: Registry):
        self.settings = settings
        # Actual listen port when launched by the CLI, including an ephemeral bind.
        self.proxy_port: int | None = None
        # Set in the app lifespan (`open`); None outside it.
        self.client: httpx.AsyncClient | None = None
        self.runner: CommandRunner | None = None
        self.events = EventBus()
        self.history = History()
        self.metrics = Metrics()
        # The running instances and the registry they were built from; empty
        # until `open`.
        self.instance_set = InstanceSet(
            registry,
            build=self.build,
            reconcile=self._reconcile,
            history=self.history,
            metrics=self.metrics,
        )
        # Serializes config writes (read file → check revision → write → swap).
        self.config_lock = asyncio.Lock()
        # Set first thing in `aclose`: from then on no config write commits (the
        # instances it would swap in can't be built any more).
        self.closing = False
        self._closed = False
        # Control-route wait bounds (see DRAIN_WAIT_S, CONTROL_MARGIN_S).
        self.drain_wait_s = DRAIN_WAIT_S
        self.control_margin_s = CONTROL_MARGIN_S
        self._environ: Mapping[str, str] = os.environ
        self._tasks: set[asyncio.Task] = set()

    @property
    def registry(self) -> Registry:
        return self.instance_set.registry

    @property
    def instances(self) -> dict[str, ServiceInstance]:
        """The current instances by id (see `InstanceSet.instances`)."""
        return self.instance_set.instances

    @property
    def environ(self) -> Mapping[str, str]:
        """Where commands' `env:` values come from (and where names must exist)."""
        return self._environ

    def instance(self, service_id: str) -> ServiceInstance | None:
        return self.instance_set.get(service_id)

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
        """A new instance wired to this runtime (events). Only valid after
        `open`. Nothing runs until the instance set reconciles it."""
        assert self.client is not None and self.runner is not None
        return build_instance(
            service,
            self.client,
            self.runner,
            cwd=self.settings.config_path.parent,
            environ=self._environ,
            on_change=self._instance_changed,
            on_operation=self._instance_operation,
        )

    def _instance_changed(self, inst: ServiceInstance) -> None:
        # A relinquished instance (removed or replaced by a config edit) may
        # still finish an operation; it must not speak for the id any more.
        if self.instance_set.is_current(inst):
            self.events.publish("service.updated", inst.service.id)

    def _instance_operation(self, inst: ServiceInstance, rec: OperationRecord) -> None:
        if self.instance_set.is_current(inst):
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
        # First: a definition that fails to build leaves no task running.
        self.instance_set.load()
        # Reads the live map on every pass: config edits replace it.
        self._spawn(
            idle_monitor(
                lambda: self.instances.values(), self.settings.idle_check_interval_s
            ),
            name="hestia:idle-monitor",
        )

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
            if e.kind != "closed" and self.instance_set.is_current(inst):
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
        instances = self.instance_set.all()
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
