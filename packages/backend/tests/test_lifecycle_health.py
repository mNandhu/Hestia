"""ServiceLifecycle with the real ServiceHealth (and real commands): the
interleavings of readiness, observation, the start deadline and config edits.

`test_lifecycle_service.py` covers the state machine with in-memory fakes;
here the observation and readiness rules are the real ones.
"""

import asyncio
import contextlib
import os
import time
from collections import deque

import httpx
import pytest

from hestia.services.command_runner import CommandRunner
from hestia.services.driver_base import Observation, ObserveResult, OperationError
from hestia.services.health_check import ServiceHealth
from hestia.services.lifecycle_service import (
    AdmissionError,
    LifecycleState,
    ServiceLifecycle,
)
from hestia.services.registry import Service
from hestia.services.service_instance import build_instance

from command_service import Marker, wait_for
from fake_lifecycle import FakeDriver
from fake_upstream import FakeUpstream

S = LifecycleState
RUNNING, STOPPED, UNKNOWN = (
    Observation.RUNNING,
    Observation.STOPPED,
    Observation.UNKNOWN,
)
FAR = 10_000.0


def bounded(aw, timeout: float = 2.0):
    return asyncio.wait_for(aw, timeout)


async def settle() -> None:
    for _ in range(5):
        await asyncio.sleep(0)


@contextlib.asynccontextmanager
async def tcp_listener():
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        await server.wait_closed()


def service(**kw) -> Service:
    body = {
        "id": "svc",
        "upstream": "http://svc.test",
        "driver": "command",
        "start": ["start-it"],
        "stop": ["stop-it"],
        "stop_confirm_s": 0.1,
    }
    return Service.model_validate({**body, **kw})


class StatusDriver(FakeDriver):
    """A driver with a `status` command that tracks start/stop. While
    `status_gate` is set, a status call signals `status_entered` and holds.
    `next_status` answers status calls first, in order. `stop_works=False`:
    stop exits 0 (or raises `stop_error`) but the process stays up."""

    def __init__(self) -> None:
        super().__init__()
        self.state = STOPPED
        self.status_gate: asyncio.Event | None = None
        self.status_entered = asyncio.Event()
        self.next_status: deque[Observation] = deque()
        self.stop_works = True

    async def start(self, deadline: float | None = None) -> None:
        self.start_calls += 1
        self.state = RUNNING

    async def stop(self) -> None:
        self.stop_calls += 1
        if self.stop_works:
            self.state = STOPPED
        if self.stop_error is not None:
            raise self.stop_error

    async def status(self, deadline: float | None = None) -> ObserveResult | None:
        if self.status_gate is not None:
            self.status_entered.set()
            await self.status_gate.wait()
        state = self.next_status.popleft() if self.next_status else self.state
        codes = {RUNNING: 0, STOPPED: 3, UNKNOWN: 255}
        return ObserveResult(state, "status", exit_code=codes[state])


# --- finding 1: a running process is not a ready service -------------------


async def test_late_joiner_gets_no_lease_while_http_readiness_fails():
    """The status command says running, HTTP readiness keeps answering 503. The
    first request times out; a second joins while the follow-up observation
    runs. Neither may get a lease, the start is not a successful wake, and the
    running service is still cleaned up by the idle monitor."""
    upstream = FakeUpstream(lambda r: httpx.Response(503))
    svc = service(status=["status-it"], health_path="/health", start_timeout_s=0.1)
    driver = StatusDriver()
    records = []
    async with httpx.AsyncClient(transport=upstream) as client:
        health = ServiceHealth(lambda: svc, client, driver, poll_interval_s=0.01)
        lc = ServiceLifecycle(lambda: svc, driver, health, on_operation=records.append)
        await bounded(lc.reconcile())
        assert lc.state is S.COLD

        driver.status_gate = asyncio.Event()
        with pytest.raises(AdmissionError) as first:
            await bounded(lc.acquire())
        assert first.value.kind == "start_timeout"

        await bounded(driver.status_entered.wait())  # the follow-up look
        late = asyncio.create_task(lc.acquire())
        for _ in range(100):
            if lc.waiting == 1:
                break
            await asyncio.sleep(0)
        assert lc.waiting == 1
        driver.status_gate.set()

        with pytest.raises(AdmissionError) as second:
            await bounded(late)
        assert second.value.kind == "start_failed"
        assert second.value.error.kind == "start_timeout"
        assert lc.state is S.FAILED and lc.in_flight == 0
        assert lc.last_observation.state is RUNNING  # the process is up
        assert lc.cooldown_remaining_s() > 0
        await settle()
        assert [(r.kind, r.outcome, r.final_state) for r in records] == [
            ("start", "error", S.FAILED)
        ]

        # Running but not ready: the idle monitor stops it.
        driver.status_gate = None
        assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)
        await bounded(wait_for(lambda: lc.state is S.COLD))
        assert driver.stop_calls == 1 and driver.state is STOPPED


# --- finding 2: late `readiness: none` starts don't depend on HTTP ----------


async def test_late_none_start_is_settled_by_tcp_not_the_default_http_path():
    """`readiness: none`, no status command, an upstream answering 404 at `/`
    (the default health path): a launch that ends past the deadline is
    settled by a TCP connect, not by HTTP."""
    upstream = FakeUpstream(lambda r: httpx.Response(404))
    async with (
        tcp_listener() as port,
        httpx.AsyncClient(transport=upstream) as client,
    ):
        svc = service(
            upstream=f"http://127.0.0.1:{port}", readiness="none", start_timeout_s=0.05
        )
        driver = FakeDriver()
        driver.start_gate = asyncio.Event()
        health = ServiceHealth(lambda: svc, client, driver, poll_interval_s=0.01)
        lc = ServiceLifecycle(lambda: svc, driver, health)
        lc._state = S.COLD  # skip boot reconciliation (it is HTTP here)

        start = asyncio.create_task(lc.start())
        await bounded(wait_for(lambda: driver.start_calls == 1))
        await asyncio.sleep(0.08)  # the launch ends past start_timeout_s
        driver.start_gate.set()
        await bounded(start)  # no error: the port answers

        assert lc.state is S.READY and lc.ready_assumed
        assert lc.last_observation.source == "tcp"
        assert lc.last_error.kind == "start_timeout"
        assert lc.cooldown_remaining_s() == 0
        with await bounded(lc.acquire()):
            pass
        assert upstream.requests == []  # HTTP was never asked


# --- finding 3: the start command ends with the start budget ---------------


async def test_start_command_is_killed_at_the_start_deadline(tmp_path):
    """start_timeout_s 0.3, command_timeout_s 60, a start command that would
    run 30 s: the start ends shortly after the deadline (plus the kill grace
    and one look), and the slot is freed."""
    marker = Marker(tmp_path)
    svc = Service.model_validate(
        {
            "id": "cmd",
            **marker.service(
                start_delay_s=30, start_timeout_s=0.3, command_timeout_s=60
            ),
        }
    )
    runner = CommandRunner(4, kill_grace_s=0.1)
    async with httpx.AsyncClient(transport=FakeUpstream()) as client:
        inst = build_instance(svc, client, runner, cwd=tmp_path)
        lc = inst.lifecycle
        try:
            began = time.monotonic()
            with pytest.raises(AdmissionError) as e:
                await bounded(lc.acquire())
            assert e.value.kind == "start_timeout"
            await bounded(wait_for(lambda: lc.current_operation is None, 2.0), 3.0)
            assert time.monotonic() - began < 2.0
            assert lc.state is S.FAILED  # killed before it touched the marker
            assert lc.last_error.kind == "command_timeout"
            assert marker.starts == 1 and not marker.up
        finally:
            await lc.aclose()
            runner.close()


# --- finding 4: a health-path edit during a recovery probe -----------------


async def test_rebind_during_a_recovery_probe_rechecks_the_new_path(tmp_path):
    """A request finds the service `unknown` and observes it on the old health
    path. Meanwhile a tuning edit moves the health path to one that answers
    503. The old path's 200 must not make the service ready."""
    old_entered = asyncio.Event()
    old_gate = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/old":
            old_entered.set()
            await old_gate.wait()
            return httpx.Response(200)
        return httpx.Response(503)

    upstream = FakeUpstream(handler)
    body = {
        "id": "svc",
        "upstream": "http://svc.test",
        "driver": "command",
        "start": ["true"],
        "stop": ["true"],
        # Liveness can't decide (exit 2 is neither running nor stopped).
        "status": ["sh", "-c", "exit 2"],
    }
    old = Service.model_validate({**body, "health_path": "/old"})
    new = Service.model_validate({**body, "health_path": "/new"})
    runner = CommandRunner(4)
    async with httpx.AsyncClient(transport=upstream) as client:
        inst = build_instance(old, client, runner, cwd=tmp_path)
        lc = inst.lifecycle
        assert lc.state is S.UNKNOWN
        request = asyncio.create_task(lc.acquire())
        await bounded(old_entered.wait())
        inst.rebind(new)  # a tuning edit, same instance and generation
        old_gate.set()

        with pytest.raises(AdmissionError) as e:
            await bounded(request)
        assert e.value.kind == "state_unknown"
        assert lc.state is S.UNKNOWN and lc.in_flight == 0
        # /new answered 503, so liveness was asked, and it couldn't decide.
        assert lc.last_observation.source == "status"
        assert lc.last_observation.exit_code == 2
        assert [r.url.path for r in upstream.requests] == ["/old", "/new"]
        await lc.aclose()


# --- round 2: every path into `ready` passes readiness ----------------------


@pytest.mark.parametrize("how", ["unconfirmed", "error"])
async def test_recovery_after_a_failed_stop_needs_readiness(how):
    """HTTP answers 503, the status command says running. The start timed
    out (failed but up). The idle stop then fails to take it down: either it
    exits 0 and the process stays up (unconfirmed), or it errors and the look
    after it can't decide. Either way `unknown`. After the cooldown the next
    request must not get a lease on the status result alone."""
    upstream = FakeUpstream(lambda r: httpx.Response(503))
    svc = service(
        status=["status-it"],
        health_path="/health",
        start_timeout_s=0.1,
        stop_confirm_s=0.05,
    )
    driver = StatusDriver()
    async with httpx.AsyncClient(transport=upstream) as client:
        health = ServiceHealth(lambda: svc, client, driver, poll_interval_s=0.01)
        lc = ServiceLifecycle(lambda: svc, driver, health, backoff_base_s=0.05)
        await bounded(lc.reconcile())
        with pytest.raises(OperationError):
            await bounded(lc.start())
        assert lc.state is S.FAILED

        driver.stop_works = False
        if how == "error":
            driver.stop_error = OperationError("command_failed", "exit 1", exit_code=1)
            driver.next_status.append(UNKNOWN)  # the look after it: exit 255
        assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)
        await bounded(wait_for(lambda: lc.current_operation is None))
        assert lc.state is S.UNKNOWN

        await asyncio.sleep(0.06)  # the cooldown
        with pytest.raises(AdmissionError) as e:
            await bounded(lc.acquire())
        # Up, not ready: the request runs the start again, which can't pass
        # readiness (the waiter's own bound may end first).
        assert e.value.kind in ("start_failed", "start_timeout")
        assert lc.in_flight == 0
        await bounded(wait_for(lambda: lc.current_operation is None))
        assert lc.state is S.FAILED and driver.start_calls == 2
        await lc.aclose()


async def test_timed_out_launcher_with_http_503_and_no_status_is_cleaned_up():
    """The launcher was killed at the deadline after its remote side effect.
    HTTP answers 503 and there is no status command: liveness is a TCP
    connect, which succeeds, so the service is failed but up and the idle
    monitor stops it (it used to be `unknown`, with nothing to clean it up)."""
    upstream = FakeUpstream(lambda r: httpx.Response(503))
    async with (
        tcp_listener() as port,
        httpx.AsyncClient(transport=upstream) as client,
    ):
        svc = service(upstream=f"http://127.0.0.1:{port}", health_path="/health")
        driver = FakeDriver()
        driver.start_error = OperationError(
            "command_timeout", "command timed out", spawned=True
        )
        health = ServiceHealth(lambda: svc, client, driver, poll_interval_s=0.01)
        lc = ServiceLifecycle(lambda: svc, driver, health)
        lc._state = S.COLD
        with pytest.raises(OperationError):
            await bounded(lc.start())
        assert lc.state is S.FAILED
        assert (lc.last_observation.state, lc.last_observation.source) == (
            RUNNING,
            "tcp",
        )
        assert await lc.stop_if_idle(60, now=time.monotonic() + FAR)
        await bounded(wait_for(lambda: lc.current_operation is None))
        assert driver.stop_calls == 1
        await lc.aclose()


async def _hog_the_non_stop_slot(runner: CommandRunner, tmp_path) -> asyncio.Task:
    ready = tmp_path / "hog.ready"
    hog = asyncio.create_task(
        runner.run(
            ["sh", "-c", 'touch "$1"; sleep 30', "sh", str(ready)],
            env={"PATH": os.environ["PATH"]},
            cwd=tmp_path,
            timeout_s=60,
            purpose="status",
        )
    )
    await bounded(wait_for(ready.exists))
    return hog


async def test_start_without_a_command_slot_settles_at_once(tmp_path):
    """The command cap is full of other commands. The start's wait for a slot
    ends at its deadline; nothing ran, so the start fails without a
    follow-up status look (which would queue for the same capacity), and a
    forced stop isn't held behind it: it runs in the reserved stop slot."""
    marker = Marker(tmp_path)
    svc = Service.model_validate(
        {"id": "cmd", **marker.service(start_timeout_s=0.3, stop_confirm_s=0.2)}
    )
    runner = CommandRunner(2, kill_grace_s=0.1)  # one non-stop slot
    async with httpx.AsyncClient(transport=FakeUpstream()) as client:
        inst = build_instance(svc, client, runner, cwd=tmp_path)
        lc = inst.lifecycle
        lc._state = S.COLD  # boot would need the status command's slot
        hog = await _hog_the_non_stop_slot(runner, tmp_path)
        try:
            began = time.monotonic()
            start = asyncio.create_task(lc.start())
            await bounded(wait_for(lambda: lc.state is S.STARTING))
            stop = asyncio.create_task(lc.stop(force=True))
            with pytest.raises(OperationError) as e:
                await bounded(start)
            assert e.value.kind == "command_timeout" and e.value.spawned is False
            assert time.monotonic() - began < 0.6
            assert marker.starts == 0
            # The stop ran right after, in the reserved slot (its own
            # confirmation can't get a status slot either: unconfirmed).
            await bounded(wait_for(lambda: marker.stops == 1, 1.0))
            with contextlib.suppress(OperationError):
                await bounded(stop)
        finally:
            hog.cancel()
            await asyncio.gather(hog, return_exceptions=True)
            await lc.aclose()
            runner.close()


async def test_follow_up_look_is_bounded_when_no_status_slot_frees(tmp_path):
    """The start command ran and was killed at the deadline; meanwhile
    another command took the only non-stop slot. The follow-up status look
    gives up at its own deadline (the service is `unknown`) instead of
    holding the start operation until that slot frees."""
    marker = Marker(tmp_path)
    svc = Service.model_validate(
        {
            "id": "cmd",
            **marker.service(
                start_delay_s=30, start_timeout_s=0.3, command_timeout_s=0.5
            ),
        }
    )
    runner = CommandRunner(2, kill_grace_s=0.1)
    async with httpx.AsyncClient(transport=FakeUpstream()) as client:
        inst = build_instance(svc, client, runner, cwd=tmp_path)
        lc = inst.lifecycle
        lc._state = S.COLD
        start = asyncio.create_task(lc.start())
        await bounded(wait_for(lambda: marker.starts == 1))
        ready = tmp_path / "hog.ready"
        hog = asyncio.create_task(  # queues for the slot the start holds
            runner.run(
                ["sh", "-c", 'touch "$1"; sleep 30', "sh", str(ready)],
                env={"PATH": os.environ["PATH"]},
                cwd=tmp_path,
                timeout_s=60,
                purpose="status",
            )
        )
        try:
            began = time.monotonic()
            with pytest.raises(OperationError) as e:
                await bounded(start, 3.0)
            assert e.value.kind == "command_timeout"
            assert ready.exists()  # the other command got the slot
            assert time.monotonic() - began < 1.5
            assert lc.state is S.UNKNOWN
        finally:
            hog.cancel()
            await asyncio.gather(hog, return_exceptions=True)
            await lc.aclose()
            runner.close()


async def test_launcher_killed_by_a_signal_after_launching_is_looked_at(tmp_path):
    """The start command launched the service, then was killed from outside
    (exit -9). It may have had its effect: the lifecycle looks, finds the
    service up and ready, and the idle monitor can stop it. It used to be
    `failed` with nothing owed, left running for good."""
    marker = Marker(tmp_path)
    body = marker.service(idle_timeout_s=60)
    body["start"] = ["sh", "-c", 'touch "$1"; kill -9 $$', "sh", str(marker.path)]
    svc = Service.model_validate({"id": "cmd", **body})
    runner = CommandRunner(2, kill_grace_s=0.1)
    async with httpx.AsyncClient(transport=FakeUpstream()) as client:
        inst = build_instance(svc, client, runner, cwd=tmp_path)
        lc = inst.lifecycle
        lc._state = S.COLD
        try:
            await bounded(lc.start())  # ready, only late
            assert marker.up and lc.state is S.READY
            assert lc.last_error.exit_code == -9
            assert await lc.stop_if_idle(60, now=time.monotonic() + FAR)
            await bounded(wait_for(lambda: lc.state is S.COLD))
            assert not marker.up
        finally:
            await lc.aclose()
            runner.close()


async def test_handed_off_launch_that_comes_up_after_its_look_is_cleaned_up(
    tmp_path,
):
    """The launcher handed the start off (a detached process here, a remote
    host in real life) and was killed at the deadline. The look right after
    sees the service down; it comes up later. The idle monitor's follow-up
    look finds it, and it is stopped once idle."""
    marker = Marker(tmp_path)
    body = marker.service(start_timeout_s=0.3, command_timeout_s=5, idle_timeout_s=60)
    handoff = tmp_path / "handoff"
    body["start"] = [
        "sh",
        "-c",
        'setsid sh -c \'while [ ! -e "$1" ]; do sleep 0.02; done; touch "$2"\' '
        'sh "$1" "$2" & sleep 30',
        "sh",
        str(handoff),
        str(marker.path),
    ]
    svc = Service.model_validate({"id": "cmd", **body})
    runner = CommandRunner(2, kill_grace_s=0.1)
    async with httpx.AsyncClient(transport=FakeUpstream()) as client:
        inst = build_instance(svc, client, runner, cwd=tmp_path)
        lc = inst.lifecycle
        lc._state = S.COLD
        try:
            with pytest.raises(OperationError) as e:
                await bounded(lc.start(), 3.0)
            assert e.value.kind == "command_timeout"
            assert lc.state is S.FAILED and not marker.up
            handoff.touch()  # the handed-off start now completes
            await bounded(wait_for(lambda: marker.up))
            assert await lc.recheck_if_due(60, now=time.monotonic() + FAR)
            await bounded(wait_for(lambda: lc.current_operation is None))
            assert lc.state is S.READY
            assert await lc.stop_if_idle(60, now=time.monotonic() + FAR)
            await bounded(wait_for(lambda: lc.state is S.COLD))
            assert not marker.up
        finally:
            handoff.touch()
            await lc.aclose()
            runner.close()


async def test_rebind_between_readiness_and_liveness_looks_again():
    """A late start: readiness on the old health path says 503; while the
    liveness look (status) runs, a tuning edit moves the health path to one
    that answers 200. The stale 503 must not fail the start: both looks run
    again on the new definition, and the service is ready."""
    upstream = FakeUpstream(
        lambda r: httpx.Response(200 if r.url.path == "/new" else 503)
    )
    old = service(status=["status-it"], health_path="/old", start_timeout_s=0.05)
    new = service(status=["status-it"], health_path="/new", start_timeout_s=0.05)
    driver = StatusDriver()
    async with httpx.AsyncClient(transport=upstream) as client:
        current = old  # the instance's definition, as `ServiceInstance` holds it

        def definition() -> Service:
            return current

        health = ServiceHealth(definition, client, driver, poll_interval_s=0.01)
        lc = ServiceLifecycle(definition, driver, health)
        lc._state = S.COLD
        driver.status_gate = asyncio.Event()
        start = asyncio.create_task(lc.start())
        await bounded(driver.status_entered.wait())  # liveness, after the 503
        current = new  # what `ServiceInstance.rebind` does
        driver.status_gate.set()
        await bounded(start)  # late, but ready
        assert lc.state is S.READY
        assert lc.last_error.kind == "start_timeout"
        assert upstream.requests[-1].url.path == "/new"
        await lc.aclose()


async def test_an_edit_and_its_undo_during_a_look_still_look_again(
    tmp_path, monkeypatch
):
    """Re-applying the definition a look started with (the same `Service`
    object, e.g. the same registry applied again) while the look runs must
    not pass off a result taken partly under the edit: the instance's
    binding changed twice, so the look runs again on the current one."""
    upstream = FakeUpstream(lambda r: httpx.Response(503))  # never ready
    a = service(status=["status-it"], health_path="/h", command_timeout_s=10)
    b = a.model_copy(update={"command_timeout_s": 1})
    runner = CommandRunner(4)
    async with httpx.AsyncClient(transport=upstream) as client:
        inst = build_instance(a, client, runner, cwd=tmp_path)
        entered, read = asyncio.Event(), asyncio.Event()
        read_gate, answer_gate = asyncio.Event(), asyncio.Event()

        async def status(deadline: float | None = None) -> ObserveResult:
            # Answers by the definition it reads: up under `a`, undecided
            # (as if timed out) under `b`.
            entered.set()
            await read_gate.wait()
            seen = inst.service
            read.set()
            await answer_gate.wait()
            state = RUNNING if seen.command_timeout_s == 10 else UNKNOWN
            return ObserveResult(state, "status")

        monkeypatch.setattr(inst.driver, "status", status)
        look = asyncio.create_task(inst.health.assess())
        await bounded(entered.wait())  # liveness, after readiness said 503
        inst.rebind(b)
        read_gate.set()
        await bounded(read.wait())
        inst.rebind(a)  # back to the very object the look started with
        answer_gate.set()
        result = await bounded(look)
        assert not result.ready
        assert result.observation.state is RUNNING  # all of it under `a`
        runner.close()


async def test_boot_adopts_a_running_none_service_by_tcp():
    """`readiness: none`, no status command, 404 at `/` (the default health
    path), the port open: boot adopts it as ready (assumed), without HTTP."""
    upstream = FakeUpstream(lambda r: httpx.Response(404))
    async with (
        tcp_listener() as port,
        httpx.AsyncClient(transport=upstream) as client,
    ):
        svc = service(upstream=f"http://127.0.0.1:{port}", readiness="none")
        driver = FakeDriver()
        lc = ServiceLifecycle(
            lambda: svc, driver, ServiceHealth(lambda: svc, client, driver)
        )
        obs = await bounded(lc.reconcile())
        assert (obs.state, obs.source) == (RUNNING, "tcp")
        assert lc.state is S.READY and lc.ready_assumed
        with await bounded(lc.acquire()):
            pass
        assert driver.start_calls == 0 and upstream.requests == []


async def test_boot_adopts_up_but_not_ready_as_failed():
    """HTTP 503, the port open, no status command: found at boot, the
    service is `failed` but up. No cooldown (Hestia made no start); the idle
    monitor stops it."""
    upstream = FakeUpstream(lambda r: httpx.Response(503))
    async with (
        tcp_listener() as port,
        httpx.AsyncClient(transport=upstream) as client,
    ):
        svc = service(upstream=f"http://127.0.0.1:{port}", health_path="/health")
        driver = FakeDriver()
        lc = ServiceLifecycle(
            lambda: svc, driver, ServiceHealth(lambda: svc, client, driver)
        )
        await bounded(lc.reconcile())
        assert lc.state is S.FAILED and lc.cooldown_remaining_s() == 0
        assert lc.last_observation.source == "tcp"
        assert await lc.stop_if_idle(60, now=time.monotonic() + FAR)
        await bounded(wait_for(lambda: lc.current_operation is None))
        assert driver.stop_calls == 1
        await lc.aclose()
