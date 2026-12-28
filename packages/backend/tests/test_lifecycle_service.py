"""ServiceLifecycle: state machine, leases, single-flight operations, races.

Races are sequenced with gates (`fake_lifecycle`) and by yielding to the loop
(`until`), never with sleeps; the only sleeps wait out a deliberately tiny
cooldown or start timeout.
"""

import asyncio
import time

import pytest

from hestia.services.driver_base import Observation, OperationError
from hestia.services.lifecycle_service import (
    AdmissionError,
    LifecycleError,
    LifecycleState,
    ServiceLifecycle,
)
from hestia.services.registry import Service

from fake_lifecycle import FakeDriver, FakeHealth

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
        lambda: service,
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

    driver.start_error = None
    await bounded(lc.start())
    assert lc.state is S.READY
    assert lc.cooldown_remaining_s() == 0

    # The success reset the count: the next failure backs off from the base.
    await bounded(lc.stop())
    driver.start_error = OperationError("command_failed", "exit 1", exit_code=1)
    with pytest.raises(OperationError):
        await bounded(lc.start())
    assert 9 < lc.cooldown_remaining_s() <= 10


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


@pytest.mark.parametrize(
    "error", [None, OperationError("command_timeout", "start timed out")]
)
async def test_timed_out_start_that_passes_readiness_late_is_adopted(error):
    # Slow, not broken: readiness (or the start command) ran out of time, but
    # one more look in the readiness mode passes. The start reached its goal:
    # it succeeds, and the idle monitor can stop the service later.
    records = []
    lc, driver, health = await cold(on_operation=records.append)
    driver.start_error = error
    if error is not None:
        driver.health = None  # the command timed out after launching it
        health.observation = Observation.RUNNING
    health.ready = False

    lease = await bounded(lc.acquire())  # a waiter with time left is served

    assert health.observe_calls == 2  # reconcile + the late look
    assert lc.state is S.READY and not lc.ready_assumed
    assert lc.last_error.kind == (error.kind if error else "start_timeout")
    assert lc.last_observation.state is Observation.RUNNING
    assert lc.cooldown_remaining_s() == 0
    await settle()
    assert [(r.kind, r.outcome, r.final_state, r.error) for r in records] == [
        ("start", "ok", S.READY, None)
    ]
    lease.release()
    driver.health = health  # so the stop is observed
    assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)
    await until(lambda: lc.state is S.COLD)


@pytest.mark.parametrize(
    "error", [None, OperationError("command_timeout", "start timed out")]
)
async def test_timed_out_start_running_but_not_ready_fails(error):
    # The process is up (status, say) but readiness still says no: no lease,
    # a failed wake with cooldown, and the idle monitor may stop it.
    records = []
    lc, driver, health = await cold(on_operation=records.append, idle_timeout_s=60)
    driver.start_error = error
    if error is not None:
        driver.health = None  # the command timed out after launching it
        health.observation = Observation.RUNNING
    health.ready = False
    health.ready_observation = Observation.UNKNOWN  # e.g. HTTP 503

    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())

    assert e.value.kind == "start_failed"
    assert lc.state is S.FAILED and lc.in_flight == 0
    assert lc.last_observation.state is Observation.RUNNING
    assert lc.cooldown_remaining_s() > 0
    await settle()
    assert [(r.outcome, r.final_state) for r in records] == [("error", S.FAILED)]
    # The idle clock starts at the failure, not at the last request.
    assert lc.idle_for() < 1
    assert not await lc.stop_if_idle(60)
    driver.health = health  # so the stop is observed
    assert await lc.stop_if_idle(60, now=time.monotonic() + FAR)
    await until(lambda: lc.state is S.COLD)
    assert driver.stop_calls == 1


async def test_failed_start_not_seen_running_is_not_idle_stopped():
    lc, driver, _ = await cold()
    driver.start_error = OperationError("command_failed", "exit 1", exit_code=1)
    with pytest.raises(AdmissionError):
        await bounded(lc.acquire())
    assert lc.state is S.FAILED
    assert not await lc.stop_if_idle(0, now=time.monotonic() + FAR)


async def test_failed_stop_of_a_failed_running_service_stays_failed():
    # A stop that fails while the service is still up must not turn
    # "running, never seen ready" into `ready`.
    lc, driver, health = await cold()
    health.ready = False
    health.ready_observation = Observation.UNKNOWN
    with pytest.raises(OperationError):
        await bounded(lc.start())
    assert lc.state is S.FAILED

    driver.stop_error = OperationError("command_failed", "exit 1", exit_code=1)
    assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)
    await until(lambda: lc.current_operation is None)
    assert lc.state is S.FAILED
    assert lc.last_observation.state is Observation.RUNNING
    # Still the idle monitor's to retry.
    driver.stop_error = None
    assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)
    await until(lambda: lc.state is S.COLD)


@pytest.mark.parametrize(
    "retry_error",
    [
        OperationError("command_failed", "exit 1", exit_code=1),
        # Never ran: no command slot before the deadline.
        OperationError("command_timeout", "no slot", spawned=False),
    ],
)
async def test_a_failed_retry_keeps_the_cleanup_of_a_service_seen_up(retry_error):
    # Up but never ready, then a retry fails without a look (its command
    # exits nonzero, or never runs): the first process may still be up, so
    # the idle monitor must still stop it.
    lc, driver, health = await cold(backoff=(0.01, 0.01), idle_timeout_s=60)
    health.ready = False
    health.ready_observation = Observation.UNKNOWN
    with pytest.raises(OperationError):
        await bounded(lc.start())
    assert lc.state is S.FAILED
    looks = health.observe_calls

    driver.start_error = retry_error
    with pytest.raises(OperationError):
        await bounded(lc.start())
    assert lc.state is S.FAILED
    assert health.observe_calls == looks  # no look after this failure
    # The idle clock restarts at the failed retry.
    assert not await lc.stop_if_idle(60)
    assert await lc.stop_if_idle(60, now=time.monotonic() + FAR)
    await until(lambda: lc.state is S.COLD)
    assert driver.stop_calls == 1


async def test_a_failed_start_seen_down_is_not_idle_stopped():
    # Up but not ready, then a retry times out and a look sees it down: no
    # cleanup is owed any more.
    lc, driver, health = await cold(backoff=(0.01, 0.01))
    health.ready = False
    health.ready_observation = Observation.UNKNOWN
    with pytest.raises(OperationError):
        await bounded(lc.start())
    driver.health = None
    health.observation = Observation.STOPPED
    with pytest.raises(OperationError):
        await bounded(lc.start())
    assert lc.state is S.FAILED
    assert not await lc.stop_if_idle(0, now=time.monotonic() + FAR)


async def test_failed_stop_of_a_ready_service_that_no_longer_passes_readiness():
    # The stop command fails and the service is still up, but readiness no
    # longer passes: `failed` but up, never `ready` on liveness alone.
    lc, driver, health = await ready()
    driver.stop_error = OperationError("command_failed", "exit 1", exit_code=1)
    health.ready_observation = Observation.UNKNOWN
    with pytest.raises(OperationError):
        await bounded(lc.stop())
    assert lc.state is S.FAILED and lc.cooldown_remaining_s() == 0
    health.ready = False
    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())  # runs the start again; readiness fails
    assert e.value.kind == "start_failed"
    assert lc.in_flight == 0


async def test_boot_adopts_up_but_not_ready_as_failed_without_cooldown():
    # D24, tightened: a service found up at boot is `ready` only if readiness
    # passes. Otherwise it is `failed` but up: the idle monitor stops it, and
    # (Hestia made no start) there is no cooldown: a request starts it.
    lc, driver, health = make(idle_timeout_s=60)
    health.observation = Observation.RUNNING
    health.ready_observation = Observation.UNKNOWN
    obs = await bounded(lc.reconcile())
    assert obs.state is Observation.RUNNING
    assert lc.state is S.FAILED and lc.cooldown_remaining_s() == 0
    assert lc.last_error is None
    assert not await lc.stop_if_idle(60)  # idle clock from the adoption
    assert await lc.stop_if_idle(60, now=time.monotonic() + FAR)
    await until(lambda: lc.state is S.COLD)

    lc, driver, health = make()
    health.observation = Observation.RUNNING
    health.ready_observation = Observation.UNKNOWN
    await bounded(lc.reconcile())
    health.ready_observation = None  # it finishes loading
    lease = await bounded(lc.acquire())  # no start_cooldown
    assert driver.start_calls == 1 and lc.state is S.READY
    lease.release()


async def test_boot_adoption_in_readiness_none_is_assumed():
    lc, _, health = make(readiness="none")
    health.assumed = True
    health.observation = Observation.RUNNING
    await bounded(lc.reconcile())
    assert lc.state is S.READY and lc.ready_assumed


async def test_unknown_after_an_uncertain_start_is_looked_at_again():
    # The launcher timed out after its side effect and no look could decide:
    # `unknown`. The idle monitor looks again once per idle timeout; once the
    # service is seen up (not ready) it owes cleanup and is stopped.
    lc, driver, health = await cold(backoff=(0.01, 0.01))
    driver.start_error = OperationError("command_timeout", "start timed out")
    health.observation = Observation.UNKNOWN
    with pytest.raises(AdmissionError):
        await bounded(lc.acquire())
    assert lc.state is S.UNKNOWN
    looks = health.observe_calls

    assert not await lc.recheck_if_due(60)  # not yet: one idle timeout apart
    assert await lc.recheck_if_due(60, now=time.monotonic() + FAR)
    await until(lambda: lc.current_operation is None)
    assert lc.state is S.UNKNOWN and health.observe_calls == looks + 1
    assert not await lc.recheck_if_due(60)  # the clock restarted at that look

    health.observation = Observation.RUNNING
    health.ready_observation = Observation.UNKNOWN
    assert await lc.recheck_if_due(60, now=time.monotonic() + FAR)
    await until(lambda: lc.current_operation is None)
    assert lc.state is S.FAILED
    driver.health = health
    assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)
    await until(lambda: lc.state is S.COLD)
    assert not await lc.recheck_if_due(0, now=time.monotonic() + FAR)


async def _launch_then_fail(error: OperationError, **kw):
    """A start whose launcher fails with `error`; the immediate look sees the
    service down (a remote start handed off, not up yet)."""
    lc, driver, health = await cold(backoff=(0.01, 0.01), idle_timeout_s=60, **kw)
    driver.start_error = error
    driver.health = None  # the launch has no visible effect yet
    looks = health.observe_calls
    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())
    assert e.value.kind == "start_failed"
    assert lc.state is S.FAILED
    return lc, driver, health, health.observe_calls - looks


@pytest.mark.parametrize(
    "error",
    [
        OperationError("command_timeout", "timed out", spawned=True),
        OperationError("start_timeout", "not ready"),
        # Killed by a signal from outside: it may have launched already.
        OperationError("command_failed", "killed", exit_code=-9, spawned=True),
    ],
    ids=["launcher-timeout", "readiness-timeout", "launcher-killed"],
)
async def test_a_possibly_effective_launch_seen_down_is_looked_at_again(error):
    lc, driver, health, looks = await _launch_then_fail(error)
    assert looks == 1  # the immediate look, which saw it down
    assert not await lc.stop_if_idle(0, now=time.monotonic() + FAR)
    assert not await lc.recheck_if_due(60)  # not yet: one idle timeout later

    # It comes up after all (not ready): the follow-up look finds it, and
    # Hestia owes its cleanup.
    health.observation = Observation.RUNNING
    health.ready_observation = Observation.UNKNOWN
    assert await lc.recheck_if_due(60, now=time.monotonic() + FAR)
    await until(lambda: lc.current_operation is None)
    assert lc.state is S.FAILED
    driver.health = health
    assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)
    await until(lambda: lc.state is S.COLD)


async def test_the_follow_up_look_can_find_the_start_succeeded():
    lc, _, health, _ = await _launch_then_fail(
        OperationError("command_timeout", "timed out", spawned=True)
    )
    health.observation = Observation.RUNNING
    assert await lc.recheck_if_due(60, now=time.monotonic() + FAR)
    await until(lambda: lc.current_operation is None)
    assert lc.state is S.READY  # readiness passed: the idle monitor stops it
    assert lc.cooldown_remaining_s() == 0


async def test_the_follow_up_look_is_one_look():
    # Still down at the follow-up: the start failed. No more looks, and the
    # cooldown (and the failure) stand.
    lc, _, health, _ = await _launch_then_fail(
        OperationError("command_timeout", "timed out", spawned=True),
    )
    error = lc.last_error
    assert await lc.recheck_if_due(60, now=time.monotonic() + FAR)
    await until(lambda: lc.current_operation is None)
    assert lc.state is S.FAILED and lc.last_error is error
    assert not await lc.recheck_if_due(0, now=time.monotonic() + 2 * FAR)
    assert not await lc.stop_if_idle(0, now=time.monotonic() + FAR)


async def test_the_follow_up_waits_at_least_a_start_timeout():
    # An idle timeout shorter than the start timeout must not look before a
    # slow handoff could have finished.
    lc, _, _, _ = await _launch_then_fail(
        OperationError("command_timeout", "timed out", spawned=True),
        start_timeout_s=30,
    )
    assert not await lc.recheck_if_due(1, now=time.monotonic() + 10)
    assert await lc.recheck_if_due(1, now=time.monotonic() + 31)


async def test_a_stop_that_confirms_cold_keeps_the_follow_up():
    # A manual stop seen through to `cold` says nothing about a handed-off
    # launch that may still come up: the owed look stays.
    lc, driver, health, _ = await _launch_then_fail(
        OperationError("command_timeout", "timed out", spawned=True)
    )
    await bounded(lc.stop())
    assert lc.state is S.COLD
    health.observation = Observation.RUNNING  # the launch came up after all
    health.ready_observation = Observation.UNKNOWN
    assert await lc.recheck_if_due(60, now=time.monotonic() + FAR)
    await until(lambda: lc.current_operation is None)
    assert lc.state is S.FAILED  # up, not ready: Hestia owes its cleanup
    driver.health = health
    assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)
    await until(lambda: lc.state is S.COLD)
    assert not await lc.recheck_if_due(0, now=time.monotonic() + 2 * FAR)


async def test_an_edit_never_moves_the_follow_up_earlier():
    # The look waits out the start timeout the launch had, whatever a later
    # edit sets.
    current = make_service(start_timeout_s=30, idle_timeout_s=60)
    health = FakeHealth()
    driver = FakeDriver(health)
    lc = ServiceLifecycle(lambda: current, driver, health, backoff_base_s=0.01)
    await lc.reconcile()
    driver.start_error = OperationError("command_timeout", "timed out", spawned=True)
    driver.health = None
    with pytest.raises(OperationError):
        await bounded(lc.start())
    assert lc.state is S.FAILED
    current = current.model_copy(update={"start_timeout_s": 1})  # a tuning edit
    assert not await lc.recheck_if_due(1, now=time.monotonic() + 10)
    assert await lc.recheck_if_due(1, now=time.monotonic() + 31)


async def test_a_plain_unknown_is_looked_at_once_per_idle_timeout():
    # Found `unknown` at boot: no launch to wait for, so the start timeout
    # doesn't stretch the recheck.
    lc, _, health = make(start_timeout_s=30)
    health.observation = Observation.UNKNOWN
    await bounded(lc.reconcile())
    assert lc.state is S.UNKNOWN
    assert not await lc.recheck_if_due(5, now=time.monotonic() + 1)
    assert await lc.recheck_if_due(5, now=time.monotonic() + 6)


async def test_an_unknown_after_an_uncertain_launch_waits_a_start_timeout():
    lc, driver, health = await cold(backoff=(0.01, 0.01), start_timeout_s=30)
    driver.start_error = OperationError("command_timeout", "timed out", spawned=True)
    health.observation = Observation.UNKNOWN
    with pytest.raises(OperationError):
        await bounded(lc.start())
    assert lc.state is S.UNKNOWN
    assert not await lc.recheck_if_due(5, now=time.monotonic() + 10)
    assert await lc.recheck_if_due(5, now=time.monotonic() + 31)


async def test_a_start_that_succeeds_ends_the_start_timeout_floor():
    lc, driver, health = await cold(backoff=(0.01, 0.01), start_timeout_s=30)
    driver.start_error = OperationError("command_timeout", "timed out", spawned=True)
    with pytest.raises(OperationError):
        await bounded(lc.start())
    driver.start_error = None
    await bounded(lc.start())
    assert lc.state is S.READY
    health.confirm = Observation.UNKNOWN  # an unconfirmed stop: `unknown`
    with pytest.raises(OperationError):
        await bounded(lc.stop())
    assert lc.state is S.UNKNOWN
    assert await lc.recheck_if_due(5, now=time.monotonic() + 6)


async def test_the_follow_up_survives_a_retry_that_never_ran():
    lc, driver, health, _ = await _launch_then_fail(
        OperationError("command_timeout", "timed out", spawned=True)
    )
    await asyncio.sleep(0.02)  # past the cooldown
    driver.start_error = OperationError("command_timeout", "no slot", spawned=False)
    with pytest.raises(OperationError):
        await bounded(lc.start())
    health.observation = Observation.RUNNING
    health.ready_observation = Observation.UNKNOWN
    assert await lc.recheck_if_due(60, now=time.monotonic() + FAR)
    await until(lambda: lc.current_operation is None)
    driver.health = health
    assert await lc.stop_if_idle(0, now=time.monotonic() + FAR)


@pytest.mark.parametrize(
    "error",
    [
        OperationError("command_failed", "exit 1", exit_code=1, spawned=True),
        OperationError("command_timeout", "no slot", spawned=False),
        OperationError("executable_not_found", "missing", spawned=False),
    ],
    ids=["launcher-said-no", "never-ran", "missing"],
)
async def test_a_launch_that_changed_nothing_is_not_looked_at(error):
    lc, _, _, looks = await _launch_then_fail(error)
    assert looks == 0
    assert not await lc.recheck_if_due(0, now=time.monotonic() + FAR)


async def test_start_command_gets_the_start_deadline():
    lc, driver, health = await cold(start_timeout_s=7)
    before = time.monotonic()
    await bounded(lc.start())
    [deadline] = driver.start_deadlines
    assert before + 7 <= deadline <= time.monotonic() + 7
    assert health.deadlines == [deadline]  # one budget for launch and readiness


async def test_control_start_adopts_a_late_start():
    lc, _, health = await cold()
    health.ready = False  # readiness ran out; one more look passes
    await bounded(lc.start())  # no error: the service is up and ready
    assert lc.state is S.READY


async def test_readiness_none_past_the_deadline_is_not_assumed():
    # The start command finished after start_timeout_s: a liveness look (the
    # status command or TCP), not an assumption, decides.
    lc, driver, health = await cold(start_timeout_s=0.02, readiness="none")
    health.assumed = True
    driver.start_gate = asyncio.Event()
    start = asyncio.create_task(lc.start())
    await until(lambda: driver.start_calls == 1)
    await asyncio.sleep(0.03)  # past the start timeout
    driver.start_gate.set()
    await bounded(start)
    assert health.observe_calls == 2  # reconcile + the late look
    assert lc.state is S.READY
    assert lc.ready_assumed  # alive, but readiness is still not checked
    assert lc.last_error.kind == "start_timeout"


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
    assert lc.in_flight == 1  # b still holds its lease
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
    driver.start_error = OperationError("command_failed", "nope", exit_code=1)
    # As after a very long outage: more failures than 2**n can count in a float.
    for _ in range(1100):
        with pytest.raises(OperationError):
            await lc.start()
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
    assert e.value.kind == "shutting_down"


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
    assert e.value.kind == "shutting_down"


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
    records = []
    lc, _, _ = await ready(on_operation=records.append)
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


async def test_relinquished_lifecycle_never_starts():
    # (Its reports are cut at the instance's channel: test_instance_set.)
    lc, _, _ = await ready()
    lc.relinquish()
    # Still serves while ready: in-flight and late requests finish here.
    lease = await bounded(lc.acquire())
    lease.release()
    # Control actions refuse a stale instance.
    for action in (lc.stop, lc.start):
        with pytest.raises(LifecycleError) as le:
            await bounded(action())
        assert le.value.kind == "reconfigured"
    # Not ready (e.g. stopped by an operation still in flight): no wake.
    lc, driver, _ = await cold()
    lc.relinquish()
    with pytest.raises(AdmissionError) as e:
        await bounded(lc.acquire())
    assert e.value.kind == "reconfigured" and driver.start_calls == 0


# --- idle command (D33) ----------------------------------------------------

IDLE = {"idle_command": ["free-it"], "idle_command_after_s": 60}


async def test_idle_command_runs_once_per_idle_period():
    lc, driver, _ = await ready(**IDLE)
    start = time.monotonic()
    assert lc.idle_command_state == "waiting"
    assert not await lc.run_idle_command_if_due(start + 30)
    assert await lc.run_idle_command_if_due(start + 61)
    await until(lambda: lc._idle_task is None)
    assert not await lc.run_idle_command_if_due(start + FAR)
    assert driver.idle_calls == 1
    assert lc.state is S.READY and lc.last_error is None
    assert lc.idle_command_state == "done"
    # It didn't count as activity: the idle stop is still due.
    assert lc.idle_for(start + 61) > 60

    (await lc.acquire()).release()
    assert lc.idle_command_state == "waiting"
    assert await lc.run_idle_command_if_due(time.monotonic() + 61)
    assert lc.idle_command_state == "running"
    await until(lambda: driver.idle_calls == 2)


async def test_idle_command_needs_a_ready_unused_service():
    lc, driver, _ = await cold(**IDLE)
    assert not await lc.run_idle_command_if_due(time.monotonic() + FAR)
    lease = await bounded(lc.acquire())
    assert not await lc.run_idle_command_if_due(time.monotonic() + FAR)
    lease.release()
    lc.relinquish()
    assert not await lc.run_idle_command_if_due(time.monotonic() + FAR)
    plain, _, _ = await ready()
    assert not await plain.run_idle_command_if_due(time.monotonic() + FAR)
    assert driver.idle_calls == 0


async def test_running_idle_command_serves_requests_and_holds_off_the_idle_stop():
    lc, driver, _ = await ready(**IDLE)
    driver.idle_gate = asyncio.Event()
    assert await lc.run_idle_command_if_due(time.monotonic() + 61)
    await until(lambda: driver.idle_calls == 1)
    (await bounded(lc.acquire())).release()
    assert not await lc.stop_if_idle(900, time.monotonic() + FAR)
    driver.idle_gate.set()
    await until(lambda: lc._idle_task is None)
    assert await lc.stop_if_idle(900, time.monotonic() + FAR)
    await until(lambda: lc.state is S.COLD)


@pytest.mark.parametrize(
    "error",
    [
        OperationError("command_failed", "idle command failed", exit_code=7),
        RuntimeError("boom"),
    ],
)
async def test_failed_idle_command_is_only_logged(error, caplog):
    lc, driver, _ = await ready(**IDLE)
    driver.idle_error = error
    assert await lc.run_idle_command_if_due(time.monotonic() + 61)
    await until(lambda: lc._idle_task is None)
    assert "idle command" in caplog.text
    assert lc.idle_command_state == "failed"
    assert lc.state is S.READY and lc.last_error is None
    assert not await lc.run_idle_command_if_due(time.monotonic() + FAR)


async def test_shutdown_cancels_a_running_idle_command():
    lc, driver, _ = await ready(**IDLE)
    driver.idle_gate = asyncio.Event()
    assert await lc.run_idle_command_if_due(time.monotonic() + 61)
    await until(lambda: driver.idle_calls == 1)
    task = lc._idle_task
    await bounded(lc.aclose())
    assert task is not None and task.cancelled()
