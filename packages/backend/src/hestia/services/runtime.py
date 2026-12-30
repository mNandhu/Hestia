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
import uuid
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass, replace
from typing import Any

import httpx
from starlette.requests import HTTPConnection

from hestia.core.config import Settings
from hestia.services.command_runner import KILL_GRACE_S, CommandRunner
from hestia.services.driver_base import OperationError
from hestia.services.driver_command import CHOOSE_TIMEOUT_S, command_env
from hestia.services.driver_process import ProcessTable
from hestia.services.events import ActionRecord, ControlAction, EventBus
from hestia.services.history import History
from hestia.services.instance_set import InstanceSet
from hestia.services.lifecycle_service import (
    AdmissionError,
    LifecycleError,
    LifecycleState,
)
from hestia.services.lifecycle_tasks import idle_monitor, reconcile_at_boot
from hestia.services.metrics import Metrics
from hestia.services.registry import Registry, Service, fill_in
from hestia.services.service_arguments import Choice
from hestia.services.service_instance import (
    ReportChannel,
    ServiceInstance,
    build_instance,
)
from hestia.services.service_logs import (
    LOG_TAIL_BYTES,
    LOG_TIMEOUT_S,
    LogRead,
    readable,
)
from hestia.services.service_options import OptionsRead, SharedReads
from hestia.services.state_store import StateStore

log = logging.getLogger(__name__)


# How long a control route waits for a drained stop's leases before answering
# 202 `pending` (the stop itself keeps draining as long as it takes: a long
# LLM stream is never cut by a non-forced stop).
DRAIN_WAIT_S = 30.0
# Slack on top of an operation's own timeouts (which include the follow-up
# look after a failed step): the kill grace of a timed-out command, plus a
# second. Past the bound the route answers `pending`.
CONTROL_MARGIN_S = KILL_GRACE_S + 1.0


class UnknownServiceError(LookupError):
    def __init__(self, service_id: str):
        super().__init__(f"unknown service {service_id!r}")
        self.service_id = service_id


class NoLogsError(LookupError):
    """The service has no `logs` command."""


class NoChooseError(LookupError):
    """The service has no `choose` command."""


# Concurrent `logs` commands and looks at the options (D43), plus the one slot
# the runner keeps for stops. They have a runner of their own: reading never
# delays a start.
LOG_COMMANDS = 4

# How long a released instance's own upstream client (`tls_ca`) stays open.
RELEASED_CLIENT_GRACE_S = 60.0


@dataclass(frozen=True)
class ControlResult:
    ok: bool
    # The wait bound passed; the action goes on, and SSE `action.finished`
    # with this `action_id` says how it ended.
    pending: bool
    error: OperationError | None
    duration_s: float
    instance: ServiceInstance  # the service's instance after the action
    action_id: str


class Runtime:
    """Tests tune the control wait bounds by assigning `drain_wait_s` and
    `control_margin_s` (or `control_bound_s` itself) on a built runtime,
    before the action they affect; the constructor takes no overrides."""

    def __init__(self, settings: Settings, registry: Registry):
        self.settings = settings
        # Actual listen port when launched by the CLI, including an ephemeral bind.
        self.proxy_port: int | None = None
        # Set in the app lifespan (`open`); None outside it.
        self.client: httpx.AsyncClient | None = None
        self.runner: CommandRunner | None = None
        self.log_runner: CommandRunner | None = None
        # `driver: process` children being ended (D36).
        self.processes = ProcessTable()
        self.events = EventBus()
        # Set on every registry swap (a config write); the per-service
        # listeners (D32) clear it and follow the new `port:` fields.
        self.registry_changed = asyncio.Event()
        self.history = History()
        self.metrics = Metrics()
        # The running instances and the registry they were built from; empty
        # until `open`.
        self.instance_set = InstanceSet(
            registry,
            build=self.build,
            reconcile=self._reconcile,
            release=self._release,
            swapped=self.registry_changed.set,
            history=self.history,
            metrics=self.metrics,
            events=self.events,
        )
        # The chosen nodes and arguments (D40, D41), next to the registry:
        # `hestia.state.json`.
        self.choices = StateStore(settings.config_path.with_suffix(".state.json"))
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
        # Running tunnels (D30), by the instance they serve.
        self._tunnels: dict[ServiceInstance, asyncio.Task] = {}
        # Released instances whose own upstream client is still to be closed.
        self._released: set[ServiceInstance] = set()
        # Background wakes for the "starting up" page (D31), one per instance.
        self._waking: dict[ServiceInstance, asyncio.Task] = {}
        # Running `logs` commands (D39), by the definition's binding and
        # the command as it runs.
        self._log_reads: dict[object, asyncio.Task[LogRead]] = {}
        self.log_timeout_s = LOG_TIMEOUT_S
        # `choose` commands run to show the options (D43).
        self._option_reads = SharedReads(self._spawn)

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

    def reserved_ports(self) -> dict[int, str]:
        """Hestia's own listeners, which no service `port:` may take (D32)."""
        return {
            self.settings.admin_port: "the dashboard",
            self.proxy_port or self.settings.port: "the proxy",
        }

    def service_on_port(self, port: int) -> ServiceInstance | None:
        """The service whose `port:` this is now (D32)."""
        for inst in self.instance_set.instances.values():
            if inst.service.port == port:
                return inst
        return None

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

    def build(self, service: Service, reports: ReportChannel) -> ServiceInstance:
        """A new instance on this runtime's client and runner, reporting
        through `reports` (the instance set's channel). Only valid after
        `open`. Nothing runs until the instance set reconciles it."""
        assert self.client is not None and self.runner is not None
        return build_instance(
            service,
            self.client,
            self.runner,
            cwd=self.settings.config_path.parent,
            environ=self._environ,
            processes=self.processes,
            reports=reports,
            node=self.choices.node(service.id),
            node_chosen=lambda node: self._save_choices(
                self.choices.set_node(service.id, node)
            ),
            argument_values=self.choices.arguments(service.id),
            arguments_chosen=lambda values: self._save_choices(
                self.choices.set_arguments(service.id, values)
            ),
            pinned=self.choices.pinned(service.id),
            pin_changed=lambda pinned: self._save_choices(
                self.choices.set_pinned(service.id, pinned)
            ),
        )

    def _save_choices(self, changed: bool) -> None:
        if changed and not self._closed:
            self._spawn(self.choices.save(), name="hestia:save-choices")

    async def open(self, client: httpx.AsyncClient) -> None:
        """Build instances, then start the idle monitor and boot reconciliation
        in the background: a hung `status` (ssh) must not delay serving."""
        self.client = client
        self.runner = CommandRunner(self.settings.max_commands)
        self.log_runner = CommandRunner(LOG_COMMANDS + 1)
        self.choices.load()
        # First: a definition that fails to build leaves no task running.
        self.instance_set.load()
        # Reads the live map on every pass: config edits replace it.
        self._spawn(
            idle_monitor(
                lambda: self.instances.values(), self.settings.idle_check_interval_s
            ),
            name="hestia:idle-monitor",
        )
        self._spawn(self._prune_retired(), name="hestia:prune-retired")

    def _reconcile(self, inst: ServiceInstance) -> None:
        tunnel = inst.upstream.tunnel
        if tunnel is not None:
            self._tunnels[inst] = self._spawn(
                tunnel.run(), name=f"hestia:{inst.service.id}:tunnel"
            )
        # `none` services are never reconciled: Hestia doesn't track their
        # state, and a boot probe would be traffic nobody asked for.
        if inst.service.has_driver:
            self._spawn(
                reconcile_at_boot(inst), name=f"hestia:{inst.service.id}:reconcile"
            )

    def _release(self, inst: ServiceInstance) -> None:
        """An instance left the set and is done: end its tunnel and the
        process it owns (`driver: process`), close its own client."""
        self._spawn(inst.driver.aclose(), name=f"hestia:{inst.service.id}:close-driver")
        task = self._tunnels.pop(inst, None)
        if task is not None:
            task.cancel()
        if inst.upstream.owns_client:
            # Not at once: a request that picked this instance just before the
            # swap may not be admitted yet (it isn't counted as busy).
            self._released.add(inst)
            self._spawn(
                self._close_later(inst), name=f"hestia:{inst.service.id}:close-client"
            )

    async def _close_later(self, inst: ServiceInstance) -> None:
        await asyncio.sleep(RELEASED_CLIENT_GRACE_S)
        # A request that slipped onto it before the swap may still stream.
        while inst.lifecycle.in_flight:
            await asyncio.sleep(self.settings.idle_check_interval_s)
        self._released.discard(inst)
        await inst.upstream.aclose()

    def wake_soon(self, inst: ServiceInstance, choice: Choice | None = None) -> None:
        """Wake the service as a request would (cooldown, queue limit and all),
        without anyone waiting on it: the "starting up" page (D31). The lease
        is released at once, so the idle clock starts when it's ready.
        `choice`: what was picked on that page (D40, D41)."""

        async def wake() -> None:
            try:
                if choice:
                    await self._pick(inst, choice)
                (await inst.lifecycle.acquire()).release()
            except AdmissionError as e:
                # Cooldown, queue full, shutting down: the page shows the state.
                log.debug("%s: wake for the page refused: %s", inst.service.id, e.kind)
            finally:
                if inst.options is not None:
                    # The start took it; one that didn't come about must not
                    # leave it to a later request's.
                    inst.options.forget_pick()

        self._for_page(inst, wake)

    def look_soon(self, inst: ServiceInstance) -> None:
        """See whether the service is up, without waking it: the page asks for
        a node only once it's known to be down."""

        async def look() -> None:
            await inst.lifecycle.reconcile()

        self._for_page(inst, look)

    async def _pick(self, inst: ServiceInstance, choice: Choice) -> None:
        lc = inst.lifecycle
        changes = lc.changes(choice)
        # With a `choose` command the same values are news too: it isn't asked.
        if lc.held or not (changes or inst.options is not None):
            return  # kept off since the pick, or nothing to change
        if changes and lc.state is LifecycleState.FAILED and lc.choice_locked:
            # Up but never ready: end it there first.
            await lc.stop(choice=choice)
        else:
            await lc.choose(choice)

    def _for_page(
        self, inst: ServiceInstance, step: Callable[[], Coroutine[Any, Any, None]]
    ) -> None:
        """One background step per instance; asking for another meanwhile does
        nothing."""
        if inst in self._waking or self._closed:
            return

        async def run() -> None:
            try:
                await step()
            finally:
                self._waking.pop(inst, None)

        self._waking[inst] = self._spawn(run(), name=f"hestia:{inst.service.id}:wake")

    def waking(self, inst: ServiceInstance) -> bool:
        return inst in self._waking

    async def read_logs(self, service_id: str) -> LogRead:
        """The service's recent log (D39), whatever its state: this neither
        wakes it nor counts as activity. Readers that come while its command
        runs share the answer. Raises UnknownServiceError, NoLogsError; a
        command that fails is a result."""
        inst = self.instance(service_id)
        if inst is None:
            raise UnknownServiceError(service_id)
        if inst.service.logs is None:
            raise NoLogsError(service_id)
        argv = fill_in(inst.service.logs, inst.command_values())
        key = (inst.binding, tuple(argv))
        task = self._log_reads.get(key)
        if task is None:
            task = self._spawn(
                self._run_logs(inst.service, argv),
                name=f"hestia:{service_id}:logs",
            )
            self._log_reads[key] = task
            task.add_done_callback(lambda _: self._log_reads.pop(key, None))
        # A reader that goes away leaves it to the others (it is bounded).
        return await asyncio.shield(task)

    async def _run_logs(self, service: Service, argv: list[str]) -> LogRead:
        assert self.log_runner is not None
        started = time.monotonic()
        error: OperationError | None = None
        try:
            result = await self.log_runner.run(
                argv,
                env=command_env(service, self._environ),
                cwd=self.settings.config_path.parent,
                timeout_s=self.log_timeout_s,
                purpose="logs",
                deadline=started + self.log_timeout_s,
                tail_bytes=LOG_TAIL_BYTES,
            )
            output, truncated = result.output_tail, result.truncated
            if result.exit_code != 0:
                error = OperationError(
                    "command_failed",
                    "The log command failed",
                    exit_code=result.exit_code,
                )
        except OperationError as e:
            error, output, truncated = e, e.output_tail or "", False
            if e.kind == "command_timeout" and e.spawned:
                e.hint = "the command must print the log and exit, not follow it"
        return LogRead(
            readable(output, truncated), truncated, error, time.monotonic() - started
        )

    # --- the `choose` command's options (D43) ---

    async def read_options(
        self, service_id: str, run: bool = True
    ) -> OptionsRead | None:
        """What the service could start with, whatever its state; wakes
        nothing. Readers that come while the command runs share the answer. Without `run`: the
        last answer, a start's included, if there is one. Raises
        UnknownServiceError, NoChooseError; a command that fails is a result."""
        inst = self.instance(service_id)
        if inst is None:
            raise UnknownServiceError(service_id)
        if inst.options is None:
            raise NoChooseError(service_id)
        if run and (task := self.options_soon(inst, 0)) is not None:
            # A reader that goes away leaves it to the others (it is bounded).
            return await asyncio.shield(task)
        return inst.options.last

    def options_soon(
        self, inst: ServiceInstance, max_age_s: float
    ) -> asyncio.Task[OptionsRead] | None:
        """Ask the command in the background, unless its last answer is recent
        enough. Returns the look in progress, if any."""
        options = inst.options
        assert options is not None
        recent = options.last is not None and options.last.age_s < max_age_s
        if self._closed or (recent and not self._option_reads.running(options)):
            return None
        assert self.log_runner is not None
        return self._option_reads.begin(options, self.log_runner, CHOOSE_TIMEOUT_S)

    def reading_options(self, inst: ServiceInstance) -> bool:
        return inst.options is not None and self._option_reads.running(inst.options)

    async def _prune_retired(self) -> None:
        while True:
            await asyncio.sleep(self.settings.idle_check_interval_s)
            self.instance_set.prune()

    # --- control (D23, D24) ---

    def control_bound_s(
        self, inst: ServiceInstance, action: ControlAction, force: bool = False
    ) -> float:
        """How long a control route waits before answering `pending`.
        start: its start_timeout_s, then the one look that settles a start
        that ran out of time. stop: the drain wait (none if forced), the stop
        command, then its confirmation or (if the command failed) a look.
        Plus `control_margin_s`. An action that must first observe a service
        in `unknown` can still answer `pending`."""
        service = inst.service
        look = inst.health.assess_budget_s()
        start = service.start_timeout_s + look
        stop = (
            (0.0 if force else self.drain_wait_s)
            + service.command_timeout_s
            + max(service.stop_confirm_s, look)
        )
        base = {"start": start, "stop": stop, "restart": stop + start}[action]
        return base + self.control_margin_s

    async def control(
        self,
        service_id: str,
        action: ControlAction,
        force: bool = False,
        hold: bool = False,
        choice: Choice | None = None,
    ) -> ControlResult:
        """Run a control action as a runtime-owned task and wait for it, bounded
        by `control_bound_s`. The caller going away (client disconnect) never
        cancels the action. Raises UnknownServiceError, LifecycleError
        (`no_driver`, `state_unknown`, `closed`, `start_cancelled`); an OperationError is a
        result (`ok=False`), not an exception. `hold` (with `stop`) also keeps
        the service off (D34), at once: requests arriving while it drains are
        refused, and it stays held if the stop fails. `choice` (with `restart`,
        D40, D41): it stops as it runs and starts on that node, with those
        arguments. A stop or restart during a start cancels the start (D42)."""
        inst = self._managed(service_id)
        if choice:
            inst.lifecycle.check_choice(choice)
        if hold:
            inst.lifecycle.hold()
        t0 = time.monotonic()
        # No await between the lookup, the reservation and the spawn: from
        # now until the action ends a config edit sees `inst` as busy.
        inst.reservations += 1
        action_id = uuid.uuid4().hex
        task = self._spawn(
            self._run_control(inst, action, force, action_id, choice),
            name=f"hestia:{service_id}:control-{action}",
        )
        done, _ = await asyncio.wait(
            {task}, timeout=self.control_bound_s(inst, action, force)
        )
        elapsed = time.monotonic() - t0
        if not done:
            current = self.instance(service_id) or inst
            return ControlResult(False, True, None, elapsed, current, action_id)
        try:
            inst = task.result()
        except OperationError as e:
            current = self.instance(service_id) or inst
            return ControlResult(False, False, e, elapsed, current, action_id)
        return ControlResult(True, False, None, elapsed, inst, action_id)

    def resume(self, service_id: str) -> ServiceInstance:
        """End a hold (D34). Raises as `control` does."""
        inst = self._managed(service_id)
        inst.lifecycle.resume()
        return inst

    async def choose(self, service_id: str, choice: Choice) -> ServiceInstance:
        """Use the node and arguments from the next start on (D40, D41). Raises
        as `control` does, plus LifecycleError `unknown_node`, `node_in_use`,
        `bad_argument`, `arguments_in_use`."""
        inst = self._managed(service_id)
        # An edit that replaces the instance meanwhile would lose the choice.
        inst.reservations += 1
        try:
            await inst.lifecycle.choose(choice)
        finally:
            inst.reservations -= 1
        return inst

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
        self,
        inst: ServiceInstance,
        action: ControlAction,
        force: bool,
        action_id: str,
        choice: Choice | None = None,
    ) -> ServiceInstance:
        """Both phases of a restart act on the same instance: the reservation
        keeps it current (a config edit meanwhile gets 409).

        Operation records come from the lifecycle alone, one per start or stop
        it ran (D23). An action that runs neither (a start of a `ready`
        service, a start or stop settled by its observation, or refused with
        `state_unknown`) adds no record. Every action ends with one
        `action.finished` carrying its `action_id`, published from the
        runtime's bus rather than the instance's report channel, so it is sent
        even if the instance is removed right after. Service state can't stand
        in for it: a restart passes through "no operation" between its stop
        and its start, and another action can start before a client reads the
        update. It comes after the action's `operation.finished` records and
        `service.updated`."""
        rec = ActionRecord(action_id, inst.service.id, action, ok=False)
        try:
            if action in ("stop", "restart"):
                restart = 1 if action == "restart" else 0
                inst.restarting += restart
                if restart:
                    inst.lifecycle.resume()  # requests wait for the start
                try:
                    await inst.lifecycle.stop(
                        force, choice=choice, restarting=bool(restart)
                    )
                finally:
                    inst.restarting -= restart
            if action in ("start", "restart"):
                await inst.lifecycle.start()
            rec = replace(rec, ok=True)
        except OperationError as e:
            rec = replace(rec, error=e)
            raise
        except LifecycleError as e:
            rec = replace(rec, refused=e.kind)
            raise
        except asyncio.CancelledError:
            # Shutdown: the stream ends with it; nothing to report.
            rec = None
            raise
        finally:
            inst.reservations -= 1
            if rec is not None:
                # After the lifecycle's own deferred reports (`call_soon`), so
                # the action's records and state come before its end.
                asyncio.get_running_loop().call_soon(
                    self.events.publish, "action.finished", rec.service_id, rec
                )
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
        # After the operations: a cancelled start may have left a process.
        await asyncio.gather(
            *(i.driver.aclose() for i in instances), return_exceptions=True
        )
        await self.choices.save()
        self._tunnels.clear()  # their tasks were cancelled above
        closing, self._released = [*instances, *self._released], set()
        await asyncio.gather(
            *(i.upstream.aclose() for i in closing), return_exceptions=True
        )
        self.events.close()
        if self.runner is not None:
            self.runner.close()
        if self.log_runner is not None:
            self.log_runner.close()
        self.client = None


def get_runtime(conn: HTTPConnection) -> Runtime:
    """FastAPI dependency."""
    return conn.app.state.runtime
