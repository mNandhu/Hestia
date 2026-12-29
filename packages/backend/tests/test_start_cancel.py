"""Stopping a service while it starts (D42)."""

import asyncio
import time

import httpx
import pytest
from test_lifecycle_service import FAR, S, bounded, cold, settle, until

from hestia.services.driver_base import Observation
from hestia.services.lifecycle_service import AdmissionError, LifecycleError

from command_service import Marker, wait_for
from fake_upstream import FakeUpstream


async def starting(**kw):
    lc, driver, health = await cold(**kw)
    driver.start_gate = asyncio.Event()
    waiter = asyncio.create_task(lc.acquire())
    await until(lambda: driver.start_calls == 1)
    return lc, driver, health, waiter


async def test_a_stop_ends_the_start_and_refuses_who_waited():
    records = []
    lc, driver, _, waiter = await starting(on_operation=records.append)
    manual = asyncio.create_task(lc.start())
    await settle()
    await bounded(lc.stop())

    assert driver.start_cancelled and driver.stop_calls == 1
    assert lc.state is S.COLD and lc.start_cancelled
    assert lc.last_error is None and lc.cooldown_remaining_s() == 0
    with pytest.raises(AdmissionError) as e:
        await bounded(waiter)
    assert e.value.kind == "start_cancelled"
    with pytest.raises(LifecycleError) as e:
        await bounded(manual)
    assert e.value.kind == "start_cancelled"
    await settle()
    assert [(r.kind, r.outcome) for r in records] == [
        ("start", "cancelled"),
        ("stop", "ok"),
    ]
    assert driver.start_calls == 1  # nothing started it again

    driver.start_gate = None
    (await bounded(lc.acquire())).release()  # the next request may
    assert lc.state is S.READY and not lc.start_cancelled


async def test_a_launch_that_was_cut_short_is_looked_at_later():
    lc, _, health, waiter = await starting(start_timeout_s=30)
    await bounded(lc.stop())
    await asyncio.gather(waiter, return_exceptions=True)
    now = time.monotonic()
    assert not await lc.recheck_if_due(0.1, now=now + 29)  # it has its whole time
    health.observation = Observation.RUNNING  # it came up after all
    assert await lc.recheck_if_due(0.1, now=now + FAR)
    await until(lambda: lc.current_operation is None)
    assert lc.state is S.READY


async def test_a_finished_launch_owes_no_look():
    lc, driver, health = await cold()
    health.ready_gate = asyncio.Event()  # launched, never ready
    waiter = asyncio.create_task(lc.acquire())
    await until(lambda: health.deadlines)
    await bounded(lc.stop())
    await asyncio.gather(waiter, return_exceptions=True)
    assert driver.stop_calls == 1 and lc.state is S.COLD
    assert not await lc.recheck_if_due(0.1, now=time.monotonic() + FAR)


async def test_a_stop_before_the_start_ran_a_step():
    lc, driver, _ = await cold()
    start = asyncio.create_task(lc.start())
    await asyncio.sleep(0)
    assert lc.state is S.STARTING
    await bounded(lc.stop())
    assert lc.state is S.COLD and driver.start_calls == 0
    with pytest.raises(LifecycleError):
        await bounded(start)


async def test_a_restart_keeps_the_waiting_requests():
    lc, driver, _, waiter = await starting()
    stop = asyncio.create_task(lc.stop(restarting=True))
    await until(lambda: driver.start_cancelled)
    driver.start_gate = None
    await bounded(stop)
    (await bounded(waiter)).release()
    assert driver.start_calls == 2 and not lc.start_cancelled


async def test_shutdown_waits_for_the_cancelled_start():
    lc, driver, _, waiter = await starting()
    stop = asyncio.create_task(lc.stop())
    await settle()
    await bounded(lc.aclose())
    await asyncio.gather(waiter, stop, return_exceptions=True)
    assert driver.start_cancelled and lc.current_operation is None


async def test_through_the_api_the_command_is_ended(make_client, tmp_path):
    marker = Marker(tmp_path)
    gate = tmp_path / "gate"
    services = {"services": {"cmd": marker.service(start_gate=gate)}}
    web = tmp_path / "web"
    (web / "_hestia").mkdir(parents=True)
    (web / "_hestia" / "wake.html").write_text("page")
    upstream = FakeUpstream(lambda r: httpx.Response(200, text="the app"))
    async with make_client(upstream, services, web_dir=web) as (c, app):
        await app.state.runtime.instance("cmd").lifecycle.reconcile()
        waiting = asyncio.create_task(c.get("/services/cmd/"))
        control = asyncio.create_task(c.post("/api/v1/services/cmd/start"))
        await wait_for(lambda: marker.starts == 1)
        r = (await c.post("/api/v1/services/cmd/stop")).json()
        assert r["ok"] and r["service"]["state"] == "cold"
        r = await waiting
        assert (r.status_code, r.json()["kind"]) == (503, "start_cancelled")
        r = await control
        assert (r.status_code, r.json()["kind"]) == (409, "start_cancelled")

        gate.touch()
        await asyncio.sleep(0.1)
        assert not marker.up  # the command is gone, not just ignored
        status = (await c.get("/_hestia/status/cmd")).json()
        assert status["cancelled"] and not status["waking"]
        assert (await c.get("/services/cmd/")).text == "the app"
        assert not (await c.get("/_hestia/status/cmd")).json()["cancelled"]


async def test_keep_off_while_starting(make_client, tmp_path):
    marker = Marker(tmp_path)
    services = {"services": {"cmd": marker.service(start_gate=tmp_path / "never")}}
    upstream = FakeUpstream(lambda r: httpx.Response(200))
    async with make_client(upstream, services) as (c, app):
        await app.state.runtime.instance("cmd").lifecycle.reconcile()
        waiting = asyncio.create_task(c.get("/services/cmd/"))
        await wait_for(lambda: marker.starts == 1)
        r = (await c.post("/api/v1/services/cmd/stop", params={"hold": True})).json()
        assert r["ok"] and r["service"]["held"]
        assert (await waiting).status_code == 503
        assert (await c.get("/services/cmd/")).json()["kind"] == "held"
        assert marker.starts == 1


PAGE = {"Origin": "http://hestia.test", "Sec-Fetch-Site": "same-origin"}


async def test_the_page_can_cancel_a_start_but_not_stop_a_service(
    make_client, tmp_path
):
    marker, other = Marker(tmp_path), Marker(tmp_path, "other")
    gate = tmp_path / "gate"
    services = {
        "cmd": marker.service(start_gate=gate),
        "quiet": other.service(start_gate=gate, wake_page=False),
        "plain": {"upstream": "http://plain.test"},
    }
    upstream = FakeUpstream(lambda r: httpx.Response(200, text="the app"))
    async with make_client(upstream, {"services": services}) as (c, app):

        async def cancel(sid="cmd", headers=PAGE):
            r = await c.post(f"/_hestia/cancel/{sid}", headers=headers)
            return r.status_code

        lifecycles = {
            sid: app.state.runtime.instance(sid).lifecycle for sid in services
        }
        lc = lifecycles["cmd"]
        await lc.reconcile()
        await lifecycles["quiet"].reconcile()
        assert await cancel() == 409  # asleep
        waiting = [
            asyncio.create_task(c.get(f"/services/{sid}/")) for sid in ("cmd", "quiet")
        ]
        await wait_for(lambda: marker.starts == other.starts == 1)
        assert await cancel(headers={}) == 403
        assert await cancel(headers={"Origin": "http://evil.test"}) == 403
        assert await cancel("nope") == 404
        assert await cancel("plain") == 409
        assert await cancel("quiet") == 409  # it has no such page
        assert lc.state is S.STARTING

        assert await cancel() == 202
        assert (await waiting[0]).json()["kind"] == "start_cancelled"
        await wait_for(lambda: lc.state is S.COLD)
        assert not lc.held

        gate.touch()
        assert (await waiting[1]).status_code == 200
        assert (await c.get("/services/cmd/")).status_code == 200
        assert await cancel() == 409  # up: not this page's to stop
        assert lc.state is S.READY and marker.up
