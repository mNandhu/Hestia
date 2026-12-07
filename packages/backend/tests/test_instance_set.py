"""InstanceSet: the busy check, build and commit order of `reconfigure`,
what happens to replaced and removed instances, and their report channels.
Instances are built over the in-memory fakes (`none`-style driver: a lease is
granted at once)."""

import asyncio
import time

import httpx
import pytest

from hestia.services.driver_base import Observation
from hestia.services.events import EventBus
from hestia.services.history import History, OperationRecord
from hestia.services.instance_set import InstanceSet, ServiceBusyError
from hestia.services.lifecycle_service import LifecycleState, ServiceLifecycle
from hestia.services.metrics import Metrics
from hestia.services.registry import Registry, Service
from hestia.services.service_instance import ReportChannel, ServiceInstance, Upstream

from fake_lifecycle import FakeDriver, FakeHealth


def relinquished(inst: ServiceInstance) -> bool:
    """Cut off from its id. Private state (nothing but tests reads it); what
    it means is shown by test_only_the_current_instance_reports_for_its_id."""
    return inst.lifecycle._relinquished and not inst.reports._open


def registry(**services: dict) -> Registry:
    return Registry.from_dict(
        {
            "services": {
                sid: {"upstream": f"http://{sid}.test", **body}
                for sid, body in services.items()
            }
        }
    )


class Harness:
    def __init__(self, reg: Registry):
        # Never used to send: these instances never reach an upstream.
        self.client = httpx.AsyncClient()
        self.built: list[str] = []
        self.reconciled: list[str] = []
        self.released: list[ServiceInstance] = []
        self.commits = 0
        self.fail_build: str | None = None
        self.fail_reconcile: str | None = None
        self.history, self.metrics, self.events = History(), Metrics(), EventBus()
        self.set = InstanceSet(
            reg,
            build=self.build,
            reconcile=self.reconcile,
            release=self.released.append,
            history=self.history,
            metrics=self.metrics,
            events=self.events,
        )
        self.set.load()

    def build(self, service: Service, reports: ReportChannel) -> ServiceInstance:
        if service.id == self.fail_build:
            raise RuntimeError("constructor failed")
        self.built.append(service.id)
        health = FakeHealth()
        driver = FakeDriver(health, manages=service.driver == "command")
        # The lifecycle reads the instance's definition, as `build_instance` wires it.
        lifecycle = ServiceLifecycle(
            lambda: inst.service,
            driver,
            health,
            on_change=reports.changed,
            on_operation=reports.operation,
        )
        inst = ServiceInstance(
            service, driver, health, lifecycle, Upstream(self.client), reports
        )
        return inst

    def reconcile(self, inst: ServiceInstance) -> None:
        if inst.service.id == self.fail_reconcile:
            raise RuntimeError("could not schedule reconciliation")
        self.reconciled.append(inst.service.id)

    def commit(self) -> None:
        self.commits += 1

    def reconfigure(self, reg: Registry):
        return self.set.reconfigure(reg, self.commit)


def test_reconfigure_reports_against_the_running_services():
    h = Harness(registry(a={}, b={}, c={}))
    a, b = h.set.get("a"), h.set.get("b")
    h.set.registry.revision = "r1"
    new = registry(
        a={"health_ok_status": [204]}, b={"upstream": "http://moved.test"}, d={}
    )
    done = h.reconfigure(new)
    assert h.commits == 1
    assert done.revision_before == "r1"
    assert done.added == ("d",)
    assert done.removed == ("c",)
    # Measured before the swap, though `a` was rebound in place.
    assert done.changed == {"a": ("health_ok_status",), "b": ("upstream",)}
    assert done.updated == ("a", "b", "d")
    assert h.set.get("a") is a and a.service.health_ok_status == [204]
    assert h.set.get("b") is not b and relinquished(b)
    assert list(h.set.instances) == ["a", "b", "d"]
    assert h.set.registry is new
    assert h.reconciled == ["a", "b", "c", "b", "d"]


def test_a_busy_instance_refuses_before_commit():
    h = Harness(registry(a={}))
    a = h.set.get("a")
    a.reservations = 1  # a control action is pending
    before = (dict(h.set.instances), h.set.registry, list(h.built))
    for reg in (registry(a={"upstream": "http://moved.test"}), registry()):
        with pytest.raises(ServiceBusyError) as e:
            h.reconfigure(reg)
        assert e.value.ids == ["a"]
    assert h.commits == 0
    assert (dict(h.set.instances), h.set.registry, h.built) == before
    assert not relinquished(a)


def test_a_failing_constructor_leaves_everything_as_it_was():
    h = Harness(registry(a={}))
    a = h.set.get("a")
    h.fail_build = "b"
    with pytest.raises(RuntimeError):
        h.reconfigure(registry(a={"health_ok_status": [204]}, b={}))
    assert h.commits == 0
    assert list(h.set.instances) == ["a"] and h.set.get("a") is a
    assert a.service.health_ok_status != [204] and not relinquished(a)


def test_a_failing_commit_leaves_the_instances_as_they_were():
    h = Harness(registry(a={}, c={}))
    a, c = h.set.get("a"), h.set.get("c")
    old = h.set.registry
    h.history.add_operation(_op("c"))

    def commit() -> None:
        raise OSError("rename failed")

    with pytest.raises(OSError):
        h.set.reconfigure(registry(a={"health_ok_status": [204]}, b={}), commit)
    assert h.set.registry is old and list(h.set.instances) == ["a", "c"]
    assert a.service.health_ok_status != [204] and not relinquished(c)
    assert h.reconciled == ["a", "c"]  # `b` was built but never reconciled
    assert h.history.operations("c")


async def test_a_removed_instance_serving_requests_is_retired_and_blocks_readd():
    h = Harness(registry(a={}))
    a = h.set.get("a")
    lease = await a.lifecycle.acquire()
    # Removal is fine with requests in flight: they finish on `a`.
    done = h.reconfigure(registry())
    assert done.removed == ("a",) and h.set.get("a") is None
    assert relinquished(a)
    assert a in h.set.all()
    # A new `a` would see no leases and could idle-stop the target under them.
    with pytest.raises(ServiceBusyError) as e:
        h.reconfigure(registry(a={}))
    assert e.value.ids == ["a"] and h.commits == 1
    assert h.released == []  # still serving: its tunnel and client stay
    lease.release()
    h.set.prune()
    assert h.released == [a]
    h.reconfigure(registry(a={}))
    new = h.set.get("a")
    assert new is not a and not relinquished(new) and relinquished(a)
    h.set.prune()
    assert h.released == [a]  # once


def test_an_idle_replaced_instance_is_released_at_the_swap():
    h = Harness(registry(a={}))
    a = h.set.get("a")
    h.reconfigure(registry(a={"upstream": "http://other.test"}))
    assert h.released == [a] and h.set.get("a") is not a
    h.reconfigure(registry(a={"upstream": "http://other.test", "health_path": "/ok"}))
    assert h.released == [a]  # a rebind releases nothing
    assert a not in h.set.all()


def test_a_removed_id_is_forgotten():
    h = Harness(registry(a={}, b={}))
    h.history.add_operation(_op("a"))
    h.metrics.record_request("a", 200, None, 0.1)
    h.reconfigure(registry(b={}))
    assert not h.history.operations("a")
    assert "a" not in h.metrics.snapshot()["services"]


async def test_only_the_current_instance_reports_for_its_id():
    h = Harness(registry(a={}))
    old = h.set.get("a")
    with h.events.subscribe() as sub:
        old.reports.operation(_op("a"))  # still current: counts
        lease = await old.lifecycle.acquire()  # its change is queued (deferred)
        h.reconfigure(registry())  # removed while serving a request
        await asyncio.sleep(0)  # the queued change arrives after the cut
        lease.release()  # the request finishes on the old instance
        old.reports.request(200, None, 0.1)
        old.reports.operation(_op("a", started_at=1.0))
        h.reconfigure(registry(a={}))
        new = h.set.get("a")
        new.reports.request(204, None, 0.1)
        new.reports.operation(_op("a", started_at=2.0))
        await asyncio.sleep(0)
        got = [(e.type, getattr(e.data, "started_at", None)) for e in await drain(sub)]
    assert got == [("operation.finished", 0.0), ("operation.finished", 2.0)]
    assert [r.started_at for r in h.history.operations("a")] == [2.0]
    counters = h.metrics.snapshot()["services"]["a"]
    assert counters["requests_total"] == 1 and counters["status_classes"]["2xx"] == 1


COMMAND = {"driver": "command", "start": ["start-it"], "stop": ["stop-it"]}


@pytest.mark.parametrize("removed", [False, True], ids=["replaced", "removed"])
async def test_an_operation_that_ended_before_a_swap_keeps_its_record(removed):
    """An idle stop finishes; its record is delivered on the next loop turn.
    A config edit in between (replacing or removing the instance) still
    gets it, ahead of its own bookkeeping: a replaced id keeps it in
    history; a removed id is forgotten, record included."""
    h = Harness(registry(a=COMMAND))
    a = h.set.get("a")
    a.health.observation = Observation.RUNNING
    await a.lifecycle.reconcile()
    assert a.lifecycle.state is LifecycleState.READY
    with h.events.subscribe() as sub:
        assert await a.lifecycle.stop_if_idle(0, now=time.monotonic() + 60)
        await a.lifecycle.stop()  # joins the idle stop, back as soon as it ends
        # The stop's record is written but not delivered yet.
        assert not h.history.operations("a")
        moved = {**COMMAND, "upstream": "http://moved.test"}
        h.reconfigure(registry() if removed else registry(a=moved))
        await asyncio.sleep(0)
        got = [e.type for e in await drain(sub)]
    assert "operation.finished" in got
    if removed:
        assert not h.history.operations("a")
        assert "a" not in h.metrics.snapshot()["services"]
    else:
        [rec] = h.history.operations("a")
        assert (rec.kind, rec.trigger, rec.outcome) == ("stop", "idle", "ok")


def test_a_reconciliation_that_cannot_be_scheduled_skips_nothing_else():
    """After the commit the swap must finish: one instance whose
    reconciliation fails to schedule is logged, and the others are still
    reconciled and removed ids forgotten."""
    h = Harness(registry(a={}, c={}))
    h.history.add_operation(_op("c"))
    h.fail_reconcile = "b"
    done = h.reconfigure(registry(a={}, b={}, d={}))
    assert done.added == ("b", "d") and done.removed == ("c",)
    assert list(h.set.instances) == ["a", "b", "d"]
    assert h.reconciled == ["a", "c", "d"]
    assert not h.history.operations("c")


async def drain(sub) -> list:
    events = []
    while True:
        try:
            events.append(await asyncio.wait_for(anext(sub), 0.05))
        except TimeoutError:
            return events


def _op(service_id: str, started_at: float = 0.0) -> OperationRecord:
    return OperationRecord(
        service_id=service_id,
        kind="start",
        trigger="manual",
        started_at=started_at,
        duration_s=0.0,
        outcome="ok",
        final_state=LifecycleState.READY,
    )
