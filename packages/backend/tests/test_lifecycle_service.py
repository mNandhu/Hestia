"""ServiceLifecycle: state machine, leases, single-flight operations, races.

Races are sequenced with events (`fake_lifecycle`), never with sleeps; the
only sleeps wait out a deliberately tiny cooldown.
"""

import asyncio
import time

import pytest
from fake_lifecycle import FakeDriver, FakeHealth

from hestia.services.driver_base import Observation, OperationError
from hestia.services.lifecycle_service import (
    AdmissionError,
    LifecycleError,
    LifecycleState,
    ServiceLifecycle,
)
from hestia.services.registry import Service

S = LifecycleState
FAR = 10_000.0  # `now` offset that makes any service look idle


def make_service(**kw) -> Service:
    body = {
        "id": "svc",
        "upstream": "http://svc.test",
        "driver": "command",
        "start": ["start-it"],
        "stop": ["stop-it"],
        "start_timeout_s": 1.0,
        "stop_confirm_s": 0.1,
    }
    return Service.model_validate({**body, **kw})


def make(
    *,
    manages: bool = True,
    on_change=None,
    on_operation=None,
    backoff=(5.0, 300.0),
    **kw,
) -> tuple[ServiceLifecycle, FakeDriver, FakeHealth]:
    health = FakeHealth()
    driver = FakeDriver(health, manages=manages)
    service = make_service(**kw) if manages else _none_service()
    lc = ServiceLifecycle(
        service,
        driver,
        health,
        on_change=on_change,
        on_operation=on_operation,
        backoff_base_s=backoff[0],
        backoff_cap_s=backoff[1],
    )
    return lc, driver, health


def _none_service() -> Service:
    return Service.model_validate({"id": "plain", "upstream": "http://plain.test"})


async def cold(**kw) -> tuple[ServiceLifecycle, FakeDriver, FakeHealth]:
    lc, driver, health = make(**kw)
    await lc.reconcile()
    assert lc.state is S.COLD
    return lc, driver, health


async def ready(**kw) -> tuple[ServiceLifecycle, FakeDriver, FakeHealth]:
    lc, driver, health = make(**kw)
    health.observation = Observation.RUNNING
    await lc.reconcile()
    assert lc.state is S.READY
    return lc, driver, health


async def until(cond, steps: int = 1000) -> None:
    """Yield to the loop until `cond()` holds; no wall-clock waiting."""
    for _ in range(steps):
        if cond():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition never became true")


def bounded(aw, timeout: float = 1.0):
    # A deadlock fails the test fast instead of hanging the suite.
    return asyncio.wait_for(aw, timeout)


# --- wake: single flight, failure, timeouts -------------------------------


async def test_concurrent_acquire_on_cold_starts_once():
    lc, driver, _ = await cold()
    driver.start_gate = asyncio.Event()
    tasks = [asyncio.create_task(lc.acquire()) for _ in range(20)]
    await until(lambda: lc.waiting == 20)
    assert lc.state is S.STARTING
    assert lc.current_operation == "start"

    driver.start_gate.set()
    leases = await bounded(asyncio.gather(*tasks))

    assert driver.start_calls == 1
    assert lc.state is S.READY
    assert (lc.in_flight, lc.waiting) == (20, 0)
    for lease in leases:
        lease.release()
    assert lc.in_flight == 0


async def test_start_failure_fails_every_waiter_of_that_attempt():
    lc, driver, _ = await cold()
    driver.start_gate = asyncio.Event()
    driver.start_error = OperationError("command_failed", "exit 1", exit_code=1)
    tasks = [asyncio.create_task(lc.acquire()) for _ in range(5)]
    await until(lambda: lc.waiting == 5)
    driver.start_gate.set()

    results = await bounded(asyncio.gather(*tasks, return_exceptions=True))

    for r in results:
        assert isinstance(r, AdmissionError)
        assert r.kind == "start_failed"
        assert r.error is driver.start_error
        assert r.error.exit_code == 1
    assert driver.start_calls == 1
    assert lc.state is S.FAILED
    assert lc.last_error is driver.start_error
    assert (lc.waiting, lc.in_flight) == (0, 0)


async def test_cooldown_rejects_then_next_request_starts_again():
    lc, driver, _ = await cold(backoff=(0.05, 1.0))
    driver.start_error = OperationError("command_failed", "exit 1", exit_code=1)
    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())
    assert e.value.kind == "start_failed"

    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())
    assert e.value.kind == "start_cooldown"
    assert 0 < e.value.retry_after_s <= 0.05
    assert driver.start_calls == 1  # no start during cooldown
    assert lc.waiting == 0

    await asyncio.sleep(0.06)  # wait out the (tiny) cooldown
    driver.start_error = None
    lease = await bounded(lc.acquire())
    assert driver.start_calls == 2
    assert lc.state is S.READY
    assert lc.last_error is None
    lease.release()


async def test_backoff_doubles_caps_and_resets_on_success():
    lc, driver, _ = await cold(backoff=(10.0, 25.0))
    driver.start_error = OperationError("command_failed", "exit 1", exit_code=1)
    with pytest.raises(AdmissionError):
        await bounded(lc.acquire())
    assert 9 < lc.cooldown_remaining_s() <= 10
    # Control-API start ignores the cooldown, so we can fail again right away.
    expected = [20, 25, 25]
    for cap in expected:
        with pytest.raises(OperationError):
            await bounded(lc.start())
        assert cap - 1 < lc.cooldown_remaining_s() <= cap
    assert lc.consecutive_failures == 4

    driver.start_error = None
    await bounded(lc.start())
    assert lc.state is S.READY
    assert lc.cooldown_remaining_s() == 0
    assert lc.consecutive_failures == 0


async def test_readiness_not_passing_fails_the_start():
    lc, driver, health = await cold()
    health.ready = False
    driver.health = None  # stays observed `stopped` after start
    t0 = time.monotonic()

    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())

    assert e.value.kind == "start_failed"
    assert e.value.error.kind == "start_timeout"
    assert lc.state is S.FAILED
    assert lc.last_error.kind == "start_timeout"
    # Readiness was given the start timeout from the operation's start.
    assert t0 + 1.0 <= health.deadlines[0] <= time.monotonic() + 1.0


async def test_waiter_wait_is_bounded_by_start_timeout():
    lc, _, health = await cold(start_timeout_s=0.05)
    health.ready_never = True

    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())

    assert e.value.kind == "start_timeout"
    assert e.value.error is None
    assert lc.waiting == 0
    assert lc.current_operation == "start"  # the operation itself is not cancelled
    await lc.aclose()


async def test_wait_bound_includes_a_stop_in_progress():
    lc, driver, _ = await ready(start_timeout_s=0.05)
    driver.stop_gate = asyncio.Event()
    assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)

    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())
    assert e.value.kind == "start_timeout"
    assert lc.waiting == 0
    driver.stop_gate.set()
    await until(lambda: lc.state is S.COLD)


@pytest.mark.parametrize(
    "error", [None, OperationError("command_timeout", "start timed out")]
)
async def test_timed_out_start_with_undecided_observation_goes_unknown(error):
    lc, driver, health = await cold(backoff=(10.0, 300.0))
    driver.health = None
    driver.start_error = error
    health.ready = False  # only matters when start itself succeeds
    health.observation = Observation.UNKNOWN

    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())

    assert e.value.kind == "start_failed"
    assert lc.state is S.UNKNOWN
    assert lc.last_error.kind == (error.kind if error else "start_timeout")
    assert lc.last_observation.state is Observation.UNKNOWN
    # Cooldown still applies, and blocks even the observation.
    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())
    assert e.value.kind == "start_cooldown"
    assert health.observe_calls == 2  # reconcile + the post-timeout look


async def test_queue_full_at_max_waiting():
    lc, driver, _ = await cold(max_waiting=3)
    driver.start_gate = asyncio.Event()
    tasks = [asyncio.create_task(lc.acquire()) for _ in range(3)]
    await until(lambda: lc.waiting == 3)

    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())
    assert e.value.kind == "queue_full"
    assert lc.waiting == 3

    driver.start_gate.set()
    leases = await bounded(asyncio.gather(*tasks))
    assert driver.start_calls == 1
    for lease in leases:
        lease.release()


async def test_cancelled_waiter_frees_slot_and_operation_keeps_running():
    lc, driver, _ = await cold(max_waiting=2)
    driver.start_gate = asyncio.Event()
    t1 = asyncio.create_task(lc.acquire())
    t2 = asyncio.create_task(lc.acquire())
    await until(lambda: lc.waiting == 2)

    t1.cancel()  # client disconnected while waiting
    with pytest.raises(asyncio.CancelledError):
        await t1
    assert lc.waiting == 1
    assert lc.current_operation == "start"
    assert not driver.start_cancelled

    t3 = asyncio.create_task(lc.acquire())  # the freed slot is usable
    await until(lambda: lc.waiting == 2)
    driver.start_gate.set()
    leases = await bounded(asyncio.gather(t2, t3))
    assert driver.start_calls == 1
    assert (lc.in_flight, lc.waiting) == (2, 0)
    for lease in leases:
        lease.release()


async def test_ready_assumed_is_recorded():
    lc, _, health = await cold()
    health.assumed = True
    lease = await bounded(lc.acquire())
    assert lc.ready_assumed
    lease.release()


# --- the lease/stop race ---------------------------------------------------


async def test_lease_first_then_idle_stop_is_refused():
    lc, driver, _ = await ready()
    lease_task = asyncio.create_task(lc.acquire())
    stop_task = asyncio.create_task(lc.stop_if_idle(0, now=time.monotonic() + FAR))
    lease, stopped = await bounded(asyncio.gather(lease_task, stop_task))

    assert stopped is False
    assert lc.state is S.READY
    assert driver.stop_calls == 0
    lease.release()
    assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)


async def test_stop_claimed_first_then_request_waits_and_rewakes():
    lc, driver, _ = await ready()
    stop_task = asyncio.create_task(lc.stop_if_idle(0, now=time.monotonic() + FAR))
    lease_task = asyncio.create_task(lc.acquire())
    stopped, lease = await bounded(asyncio.gather(stop_task, lease_task))

    assert stopped is True
    assert (driver.stop_calls, driver.start_calls) == (1, 1)
    assert lc.state is S.READY
    assert lc.in_flight == 1
    lease.release()


async def test_idle_monitor_spinning_never_stops_a_leased_service():
    lc, driver, _ = await cold()
    violations = []
    driver.on_stop = lambda: lc.in_flight and violations.append("stop with leases")
    done = False

    async def monitor():
        while not done:
            await lc.stop_if_idle(0, now=time.monotonic() + FAR)
            await asyncio.sleep(0)

    async def requests():
        for _ in range(20):
            with await lc.acquire():
                if lc.state is not S.READY:
                    violations.append(f"lease while {lc.state}")
                await asyncio.sleep(0)
            await asyncio.sleep(0)

    m = asyncio.create_task(monitor())
    await bounded(asyncio.gather(*(requests() for _ in range(5))), 5)
    done = True
    await m
    assert violations == []
    assert driver.stop_calls > 1 and driver.start_calls > 1  # it did cycle


async def test_idle_stop_respects_idle_timeout():
    lc, _, _ = await ready()
    assert not await lc.stop_if_idle(60)  # just adopted: idle clock starts now
    assert await lc.stop_if_idle(60, now=time.monotonic() + 61)
    await until(lambda: lc.state is S.COLD)


async def test_request_during_stopping_waits_then_wakes_again():
    lc, driver, _ = await cold()
    (await bounded(lc.acquire())).release()
    driver.stop_gate = asyncio.Event()
    assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)
    await until(lambda: driver.stop_calls == 1)

    task = asyncio.create_task(lc.acquire())
    await until(lambda: lc.waiting == 1)
    assert lc.state is S.STOPPING
    driver.stop_gate.set()
    lease = await bounded(task)

    assert (driver.start_calls, driver.stop_calls) == (2, 1)
    assert lc.state is S.READY
    lease.release()


# --- stop ------------------------------------------------------------------


async def test_stop_drains_leases_first():
    lc, driver, _ = await ready()
    lease = await lc.acquire()
    stop = asyncio.create_task(lc.stop())
    await until(lambda: lc.state is S.STOPPING)
    for _ in range(20):
        await asyncio.sleep(0)
    assert driver.stop_calls == 0  # still draining

    lease.release()
    await bounded(stop)
    assert driver.stop_calls == 1
    assert lc.state is S.COLD
    assert lc.last_observation.state is Observation.STOPPED


async def test_force_stop_does_not_drain():
    lc, driver, _ = await ready()
    lease = await lc.acquire()
    await bounded(lc.stop(force=True))
    assert driver.stop_calls == 1
    assert lc.state is S.COLD
    assert lc.in_flight == 1
    lease.release()
    assert lc.in_flight == 0


async def test_force_stop_escalates_a_draining_stop():
    lc, driver, _ = await ready()
    lease = await lc.acquire()
    draining = asyncio.create_task(lc.stop())
    await until(lambda: lc.state is S.STOPPING)
    await bounded(lc.stop(force=True))
    await bounded(draining)
    assert driver.stop_calls == 1
    assert lc.state is S.COLD
    lease.release()


async def test_unconfirmed_stop_goes_unknown():
    lc, _, health = await ready()
    health.confirm = Observation.RUNNING
    with pytest.raises(OperationError) as e:
        await bounded(lc.stop())
    assert e.value.kind == "stop_unconfirmed"
    assert lc.state is S.UNKNOWN
    assert lc.last_error is e.value


@pytest.mark.parametrize(
    ("seen", "state", "raises"),
    [
        (Observation.STOPPED, S.COLD, False),
        (Observation.RUNNING, S.READY, True),
        (Observation.UNKNOWN, S.UNKNOWN, True),
    ],
)
async def test_stop_command_error_is_settled_by_observation(seen, state, raises):
    lc, driver, health = await ready()
    driver.stop_error = OperationError("command_failed", "exit 1", exit_code=1)
    health.observation = seen
    if raises:
        with pytest.raises(OperationError):
            await bounded(lc.stop())
    else:
        await bounded(lc.stop())
    assert lc.state is state
    assert lc.last_error is driver.stop_error


async def test_stop_on_cold_is_a_noop():
    lc, driver, _ = await cold()
    await bounded(lc.stop())
    assert driver.stop_calls == 0


async def test_stop_from_unknown_observes_first():
    lc, driver, health = make()
    health.observation = Observation.STOPPED
    await bounded(lc.stop())
    assert (health.observe_calls, driver.stop_calls) == (1, 0)
    assert lc.state is S.COLD

    lc, driver, health = make()
    health.observation = Observation.UNKNOWN
    health.confirm = Observation.STOPPED
    await bounded(lc.stop())  # undecided: stop anyway, confirmation settles it
    assert (health.observe_calls, driver.stop_calls) == (1, 1)
    assert lc.state is S.COLD


async def test_concurrent_stops_share_one_operation():
    lc, driver, _ = await ready()
    driver.stop_gate = asyncio.Event()
    tasks = [asyncio.create_task(lc.stop()) for _ in range(3)]
    await until(lambda: driver.stop_calls == 1)
    driver.stop_gate.set()
    await bounded(asyncio.gather(*tasks))
    assert driver.stop_calls == 1


# --- unknown ---------------------------------------------------------------


async def test_unknown_request_adopts_a_running_service():
    lc, driver, health = make()
    health.observation = Observation.RUNNING
    lease = await bounded(lc.acquire())
    assert (health.observe_calls, driver.start_calls) == (1, 0)
    assert lc.state is S.READY
    lease.release()


async def test_unknown_request_starts_a_stopped_service():
    lc, driver, health = make()
    lease = await bounded(lc.acquire())
    assert (health.observe_calls, driver.start_calls) == (1, 1)
    assert lc.state is S.READY
    lease.release()


async def test_unknown_request_with_undecided_observation_is_refused():
    lc, driver, health = make()
    health.observation = Observation.UNKNOWN
    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())
    assert e.value.kind == "state_unknown"
    assert driver.start_calls == 0
    assert lc.state is S.UNKNOWN


async def test_unknown_concurrent_requests_share_one_observation():
    lc, driver, health = make()
    health.observe_gate = asyncio.Event()
    tasks = [asyncio.create_task(lc.acquire()) for _ in range(5)]
    await until(lambda: lc.waiting == 5)
    assert lc.current_operation == "observe"
    health.observe_gate.set()
    leases = await bounded(asyncio.gather(*tasks))
    assert (health.observe_calls, driver.start_calls) == (1, 1)
    for lease in leases:
        lease.release()


# --- leases ----------------------------------------------------------------


async def test_release_twice_decrements_once():
    lc, _, _ = await ready()
    a = await lc.acquire()
    b = await lc.acquire()
    a.release()
    a.release()
    assert lc.in_flight == 1
    assert a.released and not b.released
    with b:
        pass
    assert lc.in_flight == 0


async def test_release_updates_last_activity():
    lc, _, _ = await ready()
    lease = await lc.acquire()
    assert lc.idle_for() == 0
    t = time.monotonic()
    lease.release()
    assert lc.idle_for(now=t) <= 0  # last activity is at or after t


async def test_lease_is_bound_to_its_instance():
    old, _, _ = await ready()
    new, _, _ = await ready()
    lease = await old.acquire()
    keep = await new.acquire()
    lease.release()
    assert (old.in_flight, new.in_flight) == (0, 1)
    keep.release()


# --- none driver -----------------------------------------------------------


async def test_none_driver_grants_immediately_and_never_starts_or_stops():
    lc, driver, health = make(manages=False)
    assert lc.state is S.UNKNOWN
    lease = await bounded(lc.acquire())  # no waiting, whatever the state
    assert lc.in_flight == 1
    assert (driver.start_calls, health.observe_calls) == (0, 0)

    with pytest.raises(LifecycleError) as e:
        await lc.stop()
    assert e.value.kind == "no_driver"
    with pytest.raises(LifecycleError):
        await lc.start()
    assert not await lc.stop_if_idle(0, now=time.monotonic() + FAR)
    lease.release()

    health.observation = Observation.RUNNING
    await lc.reconcile()  # state is still refreshed for views
    assert lc.state is S.READY


# --- reconcile -------------------------------------------------------------


@pytest.mark.parametrize(
    ("seen", "state"),
    [
        (Observation.RUNNING, S.READY),
        (Observation.STOPPED, S.COLD),
        (Observation.UNKNOWN, S.UNKNOWN),
    ],
)
async def test_reconcile_maps_observation(seen, state):
    lc, driver, health = make()
    health.observation = seen
    t = time.monotonic()
    result = await bounded(lc.reconcile())
    assert result.state is seen
    assert lc.state is state
    assert lc.last_observation is result
    assert driver.start_calls == 0
    if state is S.READY:
        assert lc.idle_for(now=t) <= 0  # adopted: idle clock starts now


async def test_reconcile_does_not_observe_over_a_running_start():
    lc, driver, health = await cold()
    driver.start_gate = asyncio.Event()
    task = asyncio.create_task(lc.acquire())
    await until(lambda: driver.start_calls == 1)
    calls = health.observe_calls

    assert await bounded(lc.reconcile()) is None
    assert health.observe_calls == calls
    assert lc.state is S.STARTING
    driver.start_gate.set()
    (await bounded(task)).release()


async def test_concurrent_reconciles_share_one_observation():
    lc, _, health = make()
    health.observe_gate = asyncio.Event()
    tasks = [asyncio.create_task(lc.reconcile()) for _ in range(3)]
    await until(lambda: health.observe_calls == 1)
    health.observe_gate.set()
    results = await bounded(asyncio.gather(*tasks))
    assert health.observe_calls == 1
    assert results[0] is results[1] is results[2]


# --- control start -----------------------------------------------------------


async def test_control_start_joins_a_wake_in_progress():
    lc, driver, _ = await cold()
    driver.start_gate = asyncio.Event()
    waiter = asyncio.create_task(lc.acquire())
    await until(lambda: driver.start_calls == 1)
    control = asyncio.create_task(lc.start())
    for _ in range(10):
        await asyncio.sleep(0)
    driver.start_gate.set()
    await bounded(control)
    (await bounded(waiter)).release()
    assert driver.start_calls == 1
    await bounded(lc.start())  # ready: no-op
    assert driver.start_calls == 1


async def test_control_start_touches_activity():
    lc, _, _ = await cold()
    t = time.monotonic()
    await bounded(lc.start())
    assert lc.idle_for(now=t) <= 0


# --- hooks and shutdown ----------------------------------------------------


async def test_on_change_fires_on_state_and_lease_changes():
    events = []
    lc, driver, _ = make(on_change=lambda: events.append((lc.state, lc.in_flight)))
    await lc.reconcile()
    await asyncio.sleep(0)
    assert events[-1] == (S.COLD, 0)
    driver.start_gate = asyncio.Event()
    task = asyncio.create_task(lc.acquire())
    await until(lambda: driver.start_calls == 1)
    assert events[-1][0] is S.STARTING
    driver.start_gate.set()
    lease = await bounded(task)
    await asyncio.sleep(0)
    assert events[-1] == (S.READY, 1)
    lease.release()
    assert events[-1] == (S.READY, 1)  # deferred: never inline
    await asyncio.sleep(0)
    assert events[-1] == (S.READY, 0)


async def test_on_change_is_coalesced_and_never_inline():
    calls = []
    lc, _, _ = await ready(on_change=lambda: calls.append(lc.in_flight))
    await asyncio.sleep(0)
    calls.clear()
    leases = [await lc.acquire() for _ in range(3)]
    for lease in leases:
        lease.release()
    assert calls == []
    await asyncio.sleep(0)
    assert calls == [0]  # one notification, current state


async def test_on_change_raising_cancelled_cannot_corrupt_counters():
    def hook():
        raise asyncio.CancelledError

    lc, _, _ = await ready(on_change=hook)
    lease = await bounded(lc.acquire())
    assert lc.in_flight == 1
    lease.release()
    await asyncio.sleep(0)
    assert lc.in_flight == 0 and lc.waiting == 0


async def test_backoff_survives_many_failures():
    lc, driver, _ = await cold(backoff=(5.0, 300.0))
    lc._failures = 5000  # as after a very long outage
    driver.start_error = OperationError("command_failed", "nope", exit_code=1)
    with pytest.raises(OperationError):
        await bounded(lc.start())
    assert lc.state is S.FAILED
    assert 299.0 < lc.cooldown_remaining_s() <= 300.0


async def test_force_stop_wakes_a_draining_stop():
    lc, driver, _ = await ready()
    lease = await lc.acquire()
    drain = asyncio.create_task(lc.stop())
    await until(lambda: lc.state is S.STOPPING)
    await bounded(lc.stop(force=True))
    assert driver.stop_calls == 1 and lc.state is S.COLD
    await bounded(drain)
    lease.release()


async def test_no_lease_after_aclose():
    lc, _, _ = await ready()
    await lc.aclose()
    with pytest.raises(AdmissionError) as e:
        await lc.acquire()
    assert e.value.kind == "start_failed"


async def test_on_change_errors_are_contained():
    def boom():
        raise RuntimeError("hook broke")

    lc, _, _ = make(on_change=boom)
    lease = await bounded(lc.acquire())
    assert lc.state is S.READY
    lease.release()


async def test_aclose_cancels_the_running_operation():
    lc, driver, _ = await cold()
    driver.start_gate = asyncio.Event()
    waiter = asyncio.create_task(lc.acquire())
    await until(lambda: driver.start_calls == 1)

    await bounded(lc.aclose())

    assert driver.start_cancelled
    assert lc.current_operation is None
    assert lc.state is S.UNKNOWN  # interrupted start: outcome unknown (D20)
    with pytest.raises(AdmissionError) as e:
        await bounded(waiter)
    assert e.value.kind == "start_failed"


async def test_aclose_before_the_operation_ran():
    lc, driver, _ = await ready()
    assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)
    await bounded(lc.aclose())  # the stop task never got a step
    assert driver.stop_calls == 0
    assert lc.current_operation is None
    assert lc.state is S.UNKNOWN
    await lc.aclose()  # idempotent


async def test_driver_bug_does_not_wedge_the_service():
    lc, driver, _ = await cold()
    driver.start_error = RuntimeError("bug")  # type: ignore[assignment]
    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())
    assert e.value.kind == "start_failed"
    assert lc.state is S.FAILED
    assert lc.current_operation is None


# --- operation records (P3.10) ----------------------------------------------


async def settle() -> None:
    """Let deferred callbacks (call_soon) run."""
    for _ in range(5):
        await asyncio.sleep(0)


async def recorded(**kw):
    """A cold lifecycle whose records land in the returned list."""
    records = []
    lc, driver, health = await cold(on_operation=records.append, **kw)
    await settle()
    assert records == []  # observations are never recorded
    return lc, driver, health, records


async def test_request_start_and_idle_stop_are_recorded():
    lc, _, _, records = await recorded()
    before = time.time()
    (await bounded(lc.acquire())).release()
    await until(lambda: len(records) == 1)
    start = records[0]
    assert (start.service_id, start.kind, start.trigger) == ("svc", "start", "request")
    assert (start.outcome, start.final_state, start.error) == ("ok", "ready", None)
    assert before <= start.started_at <= time.time()
    assert start.duration_s >= 0 and start.force is False

    assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)
    await until(lambda: len(records) == 2)
    stop = records[1]
    assert (stop.kind, stop.trigger, stop.outcome, stop.final_state) == (
        "stop",
        "idle",
        "ok",
        "cold",
    )


async def test_manual_operations_are_recorded_as_manual():
    lc, _, _, records = await recorded()
    await bounded(lc.start())
    await bounded(lc.stop(force=True))
    await until(lambda: len(records) == 2)
    assert [(r.kind, r.trigger, r.force) for r in records] == [
        ("start", "manual", False),
        ("stop", "manual", True),
    ]


async def test_joining_keeps_the_original_trigger():
    lc, driver, _, records = await recorded()
    driver.start_gate = asyncio.Event()
    wake = asyncio.create_task(lc.acquire())
    await until(lambda: driver.start_calls == 1)
    manual = asyncio.create_task(lc.start())
    await settle()
    driver.start_gate.set()
    (await bounded(wake)).release()
    await bounded(manual)
    await settle()
    assert [(r.kind, r.trigger) for r in records] == [("start", "request")]


async def test_escalated_stop_is_recorded_forced():
    lc, _, _ = await ready()
    records = []
    lc._on_operation = records.append
    lease = await lc.acquire()
    draining = asyncio.create_task(lc.stop())
    await until(lambda: lc.state is S.STOPPING)
    await bounded(lc.stop(force=True))
    await bounded(draining)
    lease.release()
    await until(lambda: len(records) == 1)
    assert (records[0].trigger, records[0].force) == ("manual", True)


async def test_failed_start_is_recorded_with_its_error():
    lc, driver, _, records = await recorded()
    driver.start_error = OperationError("command_failed", "exit 2", exit_code=2)
    with pytest.raises(OperationError):
        await bounded(lc.start())
    await until(lambda: len(records) == 1)
    rec = records[0]
    assert (rec.outcome, rec.final_state) == ("error", "failed")
    assert rec.error is driver.start_error


async def test_cancelled_operation_is_recorded():
    lc, driver, _, records = await recorded()
    driver.start_gate = asyncio.Event()
    waiter = asyncio.create_task(lc.acquire())
    await until(lambda: driver.start_calls == 1)
    await bounded(lc.aclose())
    await until(lambda: len(records) == 1)
    assert (records[0].outcome, records[0].final_state) == ("cancelled", "unknown")
    with pytest.raises(AdmissionError):
        await waiter


async def test_record_hook_is_deferred_and_contained():
    calls = []

    def hook(rec):
        # Never inline: the operation has fully ended when the hook runs.
        calls.append((lc.current_operation, lc._lock.locked()))
        raise RuntimeError("listener bug")

    lc, _, _ = await cold(on_operation=hook)
    await bounded(lc.start())
    await until(lambda: calls)
    assert calls == [(None, False)]
    assert lc.state is S.READY


async def test_relinquished_lifecycle_records_nothing_and_never_starts():
    lc, _, _, records = await recorded()
    await bounded(lc.start())
    await until(lambda: len(records) == 1)
    lc.relinquish()
    assert lc.relinquished
    # Still serves while ready: in-flight and late requests finish here.
    lease = await bounded(lc.acquire())
    lease.release()
    # Control actions refuse a stale instance.
    for action in (lc.stop, lc.start):
        with pytest.raises(LifecycleError) as le:
            await bounded(action())
        assert le.value.kind == "reconfigured"
    lc._set_state(LifecycleState.COLD)  # e.g. stopped by an operation in flight
    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())
    assert e.value.kind == "start_failed"
    await settle()
    assert len(records) == 1
