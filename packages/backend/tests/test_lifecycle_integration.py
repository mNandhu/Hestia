"""Phase 2 through the ASGI app: wake on request, admission errors, idle stop,
boot reconciliation and service views, with real start/stop/status commands."""

import asyncio
import time

import httpx
import pytest

from hestia.core.config import Settings
from hestia.main import create_app
from hestia.services.registry import Registry

from command_service import Marker, wait_for
from conftest import API_KEY, SERVICES
from fake_upstream import FakeUpstream

FAST = {"idle_check_interval_s": 0.02}


def lifecycle(app, sid="cmd"):
    return app.state.runtime.instance(sid).lifecycle


async def test_a_failed_open_still_closes_the_runtime(tmp_path, monkeypatch):
    # The registry was checked against an environment that has since lost an
    # `env:` name, so building `b` fails inside `Runtime.open`. The lifespan
    # still runs the runtime's cleanup.
    monkeypatch.delenv("GONE_TOKEN", raising=False)
    m = Marker(tmp_path)
    services = {"a": m.service(), "b": {**m.service(), "env": ["GONE_TOKEN"]}}
    registry = Registry.from_dict({"services": services}, environ={"GONE_TOKEN": "x"})
    app = create_app(Settings(home=tmp_path, api_key=API_KEY), registry, FakeUpstream())
    rt = app.state.runtime
    with pytest.raises(KeyError):
        async with app.router.lifespan_context(app):
            pass
    assert rt.closing and rt.events.closed and rt.client is None


async def test_cold_request_wakes_then_proxies(make_client, tmp_path):
    m = Marker(tmp_path)
    up = FakeUpstream(lambda r: httpx.Response(200, text="hello"))
    async with make_client(up, {"services": {"cmd": m.service()}}) as (c, app):
        r = await c.get("/services/cmd/x")
        assert r.status_code == 200 and r.text == "hello"
        assert m.starts == 1 and m.up
        assert lifecycle(app).state == "ready" and lifecycle(app).in_flight == 0
        v = (await c.get("/api/v1/services/cmd")).json()
    assert v["state"] == "ready" and v["driver"] == "command"
    assert v["start_timeout_s"] == 5.0 and v["max_waiting"] == 100
    assert v["readiness"] == "command" and v["ready_assumed"] is False
    assert v["last_observation"]["state"] == "running"
    assert v["last_observation"]["source"] == "status"
    assert v["last_error"] is None and v["problems"] == []
    # The upstream only saw the proxied request: readiness went through `status`.
    assert [str(r.url) for r in up.requests] == ["http://cmd.test/x"]


async def test_concurrent_cold_requests_share_one_start(make_client, tmp_path):
    m = Marker(tmp_path)
    services = {"services": {"cmd": m.service(start_delay_s=0.2)}}
    async with make_client(FakeUpstream(), services) as (c, _):
        rs = await asyncio.gather(*(c.get(f"/services/cmd/{i}") for i in range(5)))
    assert [r.status_code for r in rs] == [200] * 5
    assert m.starts == 1


async def test_start_failure_503_then_cooldown(make_client, tmp_path):
    m = Marker(tmp_path)
    services = {"services": {"cmd": m.service(start_exit=7)}}
    up = FakeUpstream()
    async with make_client(up, services) as (c, app):
        r = await c.get("/services/cmd/x")
        assert r.status_code == 503
        body = r.json()
        assert body["kind"] == "start_failed"
        assert body["error"] == {"kind": "command_failed", "exit_code": 7}
        assert "secret-output" not in r.text

        r = await c.get("/services/cmd/x")
        assert r.status_code == 503 and r.json()["kind"] == "start_cooldown"
        assert 1 <= int(r.headers["retry-after"]) <= 5
        assert "secret-output" not in r.text

        v = (await c.get("/api/v1/services/cmd")).json()
        assert lifecycle(app).in_flight == 0 and lifecycle(app).waiting == 0
    assert m.starts == 1 and up.requests == []
    assert v["state"] == "failed" and 0 < v["cooldown_s"] <= 5
    assert v["last_error"] == {
        "kind": "command_failed",
        "message": "start command failed",
        "exit_code": 7,
        "hint": None,
    }
    assert "secret-output" not in str(v)


async def test_queue_full(make_client, tmp_path):
    m = Marker(tmp_path)
    services = {"services": {"cmd": m.service(start_delay_s=0.4, max_waiting=1)}}
    async with make_client(FakeUpstream(), services) as (c, app):
        first = asyncio.create_task(c.get("/services/cmd/a"))
        await wait_for(lambda: lifecycle(app).waiting == 1)
        r = await c.get("/services/cmd/b")
        assert r.status_code == 503 and r.json()["kind"] == "queue_full"
        assert "retry-after" not in r.headers
        assert (await first).status_code == 200


async def test_idle_monitor_stops_idle_service(make_client, tmp_path):
    m = Marker(tmp_path)
    services = {"services": {"cmd": m.service(idle_timeout_s=0.1)}}
    async with make_client(FakeUpstream(), services, **FAST) as (c, app):
        assert (await c.get("/services/cmd/x")).status_code == 200
        assert m.up
        await wait_for(lambda: lifecycle(app).state == "cold")
        assert not m.up and m.stops == 1
        # The next request wakes it again.
        assert (await c.get("/services/cmd/x")).status_code == 200
        assert m.starts == 2


async def test_idle_monitor_skips_services_without_idle_timeout(make_client, tmp_path):
    m = Marker(tmp_path)
    services = {"services": {"cmd": m.service(idle_timeout_s=None)}}
    async with make_client(FakeUpstream(), services, **FAST) as (c, app):
        assert (await c.get("/services/cmd/x")).status_code == 200
        await asyncio.sleep(0.2)
        assert lifecycle(app).state == "ready" and m.stops == 0


async def test_idle_command_runs_before_the_idle_stop(make_client, tmp_path):
    m = Marker(tmp_path)
    ran = tmp_path / "idle.ran"
    svc = m.service(
        idle_timeout_s=0.6,
        idle_command=["sh", "-c", 'test -e "$1" && echo x >> "$2"', "sh"]
        + [str(m.path), str(ran)],
        idle_command_after_s=0.1,
    )
    async with make_client(FakeUpstream(), {"services": {"cmd": svc}}, **FAST) as (
        c,
        app,
    ):
        assert (await c.get("/services/cmd/x")).status_code == 200
        await wait_for(ran.exists)
        assert m.stops == 0
        await wait_for(lambda: lifecycle(app).state == "cold")
        assert ran.read_text() == "x\n" and m.stops == 1


async def test_boot_adopts_running_service(make_client, tmp_path):
    m = Marker(tmp_path)
    m.path.touch()
    async with make_client(FakeUpstream(), {"services": {"cmd": m.service()}}) as (
        c,
        app,
    ):
        await wait_for(lambda: lifecycle(app).state == "ready")
        assert (await c.get("/services/cmd/x")).status_code == 200
    assert m.starts == 0


async def test_boot_observes_stopped_service_as_cold(make_client, tmp_path):
    m = Marker(tmp_path)
    async with make_client(FakeUpstream(), {"services": {"cmd": m.service()}}) as (
        _,
        app,
    ):
        await wait_for(lambda: lifecycle(app).state == "cold")
    assert m.starts == 0


async def test_slow_boot_reconciliation_does_not_block_startup(make_client, tmp_path):
    m = Marker(tmp_path)
    service = m.service(status=["sleep", "10"], command_timeout_s=30)
    t0 = time.monotonic()
    async with make_client(FakeUpstream(), {"services": {"cmd": service}}) as (
        c,
        app,
    ):
        r = await c.get("/health")
        assert r.status_code == 200
        assert time.monotonic() - t0 < 1
        assert lifecycle(app).state == "unknown"
        # The status command is running and hung.
        await wait_for(lambda: lifecycle(app).current_operation == "observe")
        await asyncio.sleep(0.1)
        assert lifecycle(app).state == "unknown"
        t1 = time.monotonic()
    # Shutdown cancels the hung observation instead of waiting for it.
    assert time.monotonic() - t1 < 2


async def test_views_show_missing_executables(make_client, tmp_path):
    m = Marker(tmp_path)
    service = m.service(start=["hestia-no-such-tool"])
    async with make_client(FakeUpstream(), {"services": {"cmd": service}}) as (c, _):
        [v] = (await c.get("/api/v1/services")).json()
    assert v["problems"] == [
        {
            "kind": "executable_not_found",
            "purpose": "start",
            "message": "executable 'hestia-no-such-tool' not found",
            "hint": "install the executable or check its path",
        }
    ]


async def test_none_service_is_proxied_without_lifecycle(make_client):
    up = FakeUpstream()
    async with make_client(up, SERVICES, **FAST) as (c, app):
        r = await c.get("/services/ollama/x")
        await asyncio.sleep(0.1)  # a few idle-monitor ticks
        v = (await c.get("/api/v1/services/ollama")).json()
        assert lifecycle(app, "ollama").current_operation is None
    assert r.status_code == 200
    # No boot probe, no start: the upstream saw only the proxied request.
    assert len(up.requests) == 1
    assert v["driver"] == "none" and v["state"] is None
    assert v["start_timeout_s"] is None and v["max_waiting"] is None
    assert v["state_age_s"] is None
    assert v["idle_timeout_s"] is None and v["last_observation"] is None
    assert v["in_flight"] == 0 and v["problems"] == []


async def test_request_during_a_real_stop_waits_then_wakes_the_service(
    make_client, tmp_path
):
    m = Marker(tmp_path)
    stop_gate = tmp_path / "stop.go"
    up = FakeUpstream(lambda r: httpx.Response(200, text="again"))
    services = {
        "services": {"cmd": m.service(stop_gate=stop_gate, idle_timeout_s=None)}
    }
    async with make_client(up, services) as (c, app):
        lc = lifecycle(app)
        assert (await c.get("/services/cmd/first")).status_code == 200
        assert m.starts == 1 and lc.in_flight == 0

        # The idle stop claims first, and its real stop script is held open.
        assert await lc.stop_if_idle(0) is True
        await wait_for(lambda: m.stops == 1)
        assert lc.state == "stopping" and m.up

        late = asyncio.create_task(c.get("/services/cmd/late"))
        await wait_for(lambda: lc.waiting == 1)
        await asyncio.sleep(0.1)  # no wake may sneak in while the stop runs
        assert not late.done() and m.starts == 1 and m.up

        stop_gate.touch()  # the stop finishes; the waiter wakes the service again
        r = await asyncio.wait_for(late, 5)
        assert r.status_code == 200 and r.text == "again"
        assert m.starts == 2 and m.stops == 1 and m.up
        assert lc.state == "ready" and lc.in_flight == 0 and lc.waiting == 0
    assert [str(r.url) for r in up.requests] == [
        "http://cmd.test/first",
        "http://cmd.test/late",
    ]


async def test_unconfirmed_stop_goes_unknown_without_output(make_client, tmp_path):
    m = Marker(tmp_path)
    # stop exits 0 (and prints) but leaves the service running
    services = {
        "services": {
            "cmd": m.service(
                stop_removes=False, stop_confirm_s=0.2, idle_timeout_s=None
            )
        }
    }
    async with make_client(FakeUpstream(), services) as (c, app):
        lc = lifecycle(app)
        assert (await c.get("/services/cmd/x")).status_code == 200
        assert await lc.stop_if_idle(0) is True
        await wait_for(lambda: lc.state == "unknown")
        assert m.stops == 1 and m.up

        r = await c.get("/api/v1/services/cmd")
        v = r.json()
    assert v["state"] == "unknown"
    assert v["last_error"]["kind"] == "stop_unconfirmed"
    assert "output_tail" not in v["last_error"]
    assert "secret-tail" not in str(v)
    assert v["last_observation"]["state"] == "running"
