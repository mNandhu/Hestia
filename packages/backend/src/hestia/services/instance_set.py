"""The set of running Service instances (D19): one owner, one reconfigure step.

`InstanceSet` holds the id → instance map, the registry it was built from and
the instances relinquished while still busy. The map changes in two places
only: `load` at startup and `reconfigure` for a config edit. `reconfigure` is
synchronous end to end (busy check, build, commit, swap), so no request can
take a lease and no operation can start between the check and the swap.

Each instance it builds gets a `ReportChannel` into the set's history,
metrics and event bus: state changes, finished operations and proxied
requests. Relinquishing an instance cuts its channel, so a relinquished
instance may finish requests and an operation, but never speaks for its id
again. That is the one place the rule lives.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass

from hestia.services.events import EventBus
from hestia.services.history import History, OperationRecord
from hestia.services.metrics import Metrics
from hestia.services.registry import Registry, Service
from hestia.services.service_instance import ReportChannel, ServiceInstance

log = logging.getLogger(__name__)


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
class Reconfigured:
    """What a `reconfigure` changed, measured against the running instances
    before it (which may differ from the file: hand edits since the last
    load)."""

    revision_before: str | None  # the running registry's revision
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: dict[str, tuple[str, ...]]  # kept ids -> fields that changed
    updated: tuple[str, ...]  # built or rebound, in registry order


def _busy(inst: ServiceInstance) -> bool:
    lc = inst.lifecycle
    return bool(
        lc.in_flight
        or lc.waiting
        or lc.current_operation is not None
        or inst.reservations
    )


def _strands(inst: ServiceInstance, edited: Service) -> bool:
    """The edit drops the node the service is up on (D40), so nothing could
    find or stop it there any more, or changes the value of an argument it was
    started with (D41). It has to be stopped or restarted first."""
    if not inst.lifecycle.choice_locked:
        return False
    return (inst.nodes is not None and inst.nodes.current not in edited.nodes) or (
        inst.arguments is not None and not inst.arguments.keeps(edited.arguments)
    )


def _operating(inst: ServiceInstance) -> bool:
    """An operation runs or a control action is pending: the instance may run
    a command against its target, so it can't be removed."""
    return inst.lifecycle.current_operation is not None or bool(inst.reservations)


class InstanceSet:
    def __init__(
        self,
        registry: Registry,
        *,
        build: Callable[[Service, ReportChannel], ServiceInstance],
        reconcile: Callable[[ServiceInstance], None],
        release: Callable[[ServiceInstance], None] = lambda inst: None,
        swapped: Callable[[], None] = lambda: None,
        history: History,
        metrics: Metrics,
        events: EventBus,
    ):
        """`build(service, reports)` makes an instance that reports through
        `reports`, with no side effects (nothing runs until
        `reconcile(instance)`, called once it is in the set). `release(instance)`
        is called once an instance is out of the set and done: relinquished
        while idle, or retired and since done (`prune`). `swapped()` is called
        after `reconfigure` installed a new registry. Neither raises."""
        self._registry = registry
        self._build_instance = build
        self._reconcile = reconcile
        self._release = release
        self._swapped = swapped
        self._history = history
        self._metrics = metrics
        self._events = events
        self._instances: dict[str, ServiceInstance] = {}
        # Relinquished instances that were still busy (requests in flight, an
        # operation): they own their target until done, and are shut down too.
        self._retired: list[ServiceInstance] = []

    @property
    def registry(self) -> Registry:
        return self._registry

    @property
    def instances(self) -> dict[str, ServiceInstance]:
        """The current map, in registry order. Replaced (not mutated) by
        `reconfigure`: read it again rather than holding on to it."""
        return self._instances

    def get(self, service_id: str) -> ServiceInstance | None:
        return self._instances.get(service_id)

    def all(self) -> list[ServiceInstance]:
        """Current and retired instances: everything shutdown must close."""
        return [*self._instances.values(), *self._retired]

    def load(self) -> None:
        """Build an instance per service of the registry and reconcile them."""
        self._instances = {s.id: self._build(s) for s in self._registry.all()}
        for inst in self._instances.values():
            self._installed(inst)

    def reconfigure(
        self, registry: Registry, commit: Callable[[], None]
    ) -> Reconfigured:
        """Make the running instances match `registry`, in one synchronous step.

        1. Busy check: raises ServiceBusyError, before `commit`; nothing changed.
        2. Build instances for new ids and changed lifecycle keys. A constructor
           that raises stops here too: `commit` isn't called.
        3. `commit()` (the file rename). If it raises, nothing here changed.
        4. Swap: rebind kept instances whose other fields changed; relinquish
           replaced and removed ones (in-flight requests finish on them; they
           never start the service again), retiring those still busy; reconcile
           the new ones; forget the history and metrics of removed ids.
           Nothing in the swap raises: the file is already renamed."""
        build, rebind, remove = self._plan(registry)
        old = self._instances
        # The running services before the swap (rebind changes them in place).
        running = {sid: inst.service for sid, inst in old.items()}
        revision_before = self._registry.revision
        built = {s.id: self._build(s) for s in build}

        commit()

        # From here on the running services must match the file.
        for s in rebind:
            old[s.id].rebind(s)
        self._instances = {s.id: built.get(s.id) or old[s.id] for s in registry.all()}
        self._registry = registry
        self._retired_busy()
        for sid, inst in old.items():
            if self._instances.get(sid) is not inst:
                # Delivers the records of operations that just ended first,
                # so a removed id's are forgotten below with the rest.
                inst.relinquish()
                if _busy(inst):
                    self._retired.append(inst)
                else:
                    self._release(inst)
        for sid in remove:
            self._history.forget(sid)
            self._metrics.forget(sid)
        for sid, inst in built.items():
            # An edit isn't a resume (D34).
            if sid in old and old[sid].lifecycle.held and inst.service.has_driver:
                inst.lifecycle.hold()
            self._installed(inst)
        self._swapped()

        updated = set(built) | {s.id for s in rebind}
        return Reconfigured(
            revision_before=revision_before,
            added=tuple(s.id for s in registry.all() if s.id not in running),
            removed=remove,
            changed={
                s.id: fields
                for s in registry.all()
                if s.id in running
                and (fields := tuple(s.changed_fields(running[s.id])))
            },
            updated=tuple(s.id for s in registry.all() if s.id in updated),
        )

    def _plan(
        self, registry: Registry
    ) -> tuple[list[Service], list[Service], tuple[str, ...]]:
        """What to build, rebind and remove. Raises ServiceBusyError if a
        lifecycle key changes on a busy instance."""
        build: list[Service] = []
        rebind: list[Service] = []
        busy: list[str] = []
        for s in registry.all():
            inst = self._instances.get(s.id)
            if inst is None:
                build.append(s)
            elif s.lifecycle_key() != inst.service.lifecycle_key():
                if _busy(inst) or _strands(inst, s):
                    busy.append(s.id)
                else:
                    build.append(s)
            elif s.changed_fields(inst.service):
                rebind.append(s)
        remove = tuple(sid for sid in self._instances if registry.get(sid) is None)
        # Removal leaves in-flight requests to finish on the old instance, but
        # an operation or control action would keep acting on the target.
        busy += [sid for sid in remove if _operating(self._instances[sid])]
        # A removed instance still serving requests owns its target until they
        # finish: a new instance with the same id would see no leases and could
        # idle-stop it under them.
        retired = {r.service.id for r in self._retired_busy()}
        busy += [s.id for s in build if s.id not in self._instances and s.id in retired]
        if busy:
            raise ServiceBusyError(busy)
        return build, rebind, remove

    def _retired_busy(self) -> list[ServiceInstance]:
        done = [i for i in self._retired if not _busy(i)]
        self._retired = [i for i in self._retired if _busy(i)]
        for inst in done:
            self._release(inst)
        return self._retired

    def prune(self) -> None:
        """Release retired instances that are done since (called periodically:
        nothing else tells the set when their last request ends)."""
        self._retired_busy()

    # --- building and reporting ---

    def _build(self, service: Service) -> ServiceInstance:
        """A new instance with its own report channel into history, metrics
        and events (cut by `ServiceInstance.relinquish`)."""
        sid = service.id
        inst: ServiceInstance | None = None

        def changed() -> None:
            # Tagged with the binding it describes: the stream drops it if a
            # config edit replaces or rebinds the instance before it is sent.
            assert inst is not None  # nothing runs before the build returns
            self._events.publish("service.updated", sid, binding=inst.binding)

        inst = self._build_instance(
            service,
            ReportChannel(
                changed=changed,
                operation=self._operation_finished,
                request=lambda status, kind, duration_s: self._metrics.record_request(
                    sid, status, kind, duration_s
                ),
            ),
        )
        return inst

    def _operation_finished(self, rec: OperationRecord) -> None:
        """Every finished start/stop goes through here: history, metrics, SSE."""
        self._history.add_operation(rec)
        self._metrics.record_operation(rec)
        self._events.publish("operation.finished", rec.service_id, rec)

    def _installed(self, inst: ServiceInstance) -> None:
        """Never raises: called once the instance is in the set, when the
        rest of the swap must still happen."""
        for p in inst.problems:
            log.warning("%s: %s command: %s", inst.service.id, p.purpose, p.message)
        try:
            self._reconcile(inst)
        except Exception:
            # Its state stays `unknown`: the idle monitor's recheck or the
            # first request looks at it.
            log.exception("%s: could not schedule reconciliation", inst.service.id)
