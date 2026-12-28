"""Control routes (P3.1, D23, D24) and operation records (P3.10) through the
management app, with real `command` services (Marker)."""

import asyncio
import json

import pytest

from hestia.api.events_stream import delta_frame
from hestia.services.instance_set import ServiceBusyError
from hestia.services.registry import Registry

from command_service import Marker, wait_for
from config_app import (
    file_client,
    gated_upstream,
    jdelete,
    jpost,
    jput,
    services_yaml,
    settle_boot,
)

PLAIN = {"upstream": "http://plain.test", "health_path": None, "readiness": "tcp"}


def text(m: Marker, **overrides) -> str:
    return services_yaml({"plain": PLAIN, "cmd": m.service(**overrides)})


def rendered(app, event) -> tuple[str, dict] | None:
    """The SSE frame a subscriber gets for `event` if it is sent now:
    (event type, payload), or None when nothing is sent."""
    frame = delta_frame(app.state.runtime, event)
    if frame is None:
        return None
    fields = dict(line.split(": ", 1) for line in frame.decode().strip().splitlines())
    return fields["event"], json.loads(fields["data"])


async def until_action_finished(app, sub, action_id: str) -> list[tuple[str, dict]]:
    """Frames a subscriber gets, rendered as it reads them, up to and
    including the `action.finished` for `action_id`."""
    seen = []
    while True:
        e = await asyncio.wait_for(anext(sub), 5)
        frame = rendered(app, e)
        if frame is None:
            continue
        seen.append(frame)
        if (
            frame[0] == "action.finished"
            and frame[1]["action"]["action_id"] == action_id
        ):
            return seen


async def operations(c, sid: str = "cmd") -> list[dict]:
    r = await c.get(f"/api/v1/services/{sid}/operations")
    assert r.status_code == 200
    return r.json()


async def test_start_stop_and_records(tmp_path):
    m = Marker(tmp_path)
    async with file_client(tmp_path, text(m)) as (c, app):
        await settle_boot(app)
        with app.state.runtime.events.subscribe() as sub:
            r = await jpost(c, "/api/v1/services/cmd/start")
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["service_id"] == "cmd" and body["action"] == "start"
            assert (body["ok"], body["pending"], body["error"]) == (True, False, None)
            assert body["service"]["state"] == "ready" and m.up
            assert body["duration_s"] >= 0

            r = await jpost(c, "/api/v1/services/cmd/stop")
            assert r.status_code == 200 and r.json()["ok"]
            assert r.json()["service"]["state"] == "cold" and not m.up

            finished = []
            while len(finished) < 2:
                ev = await asyncio.wait_for(anext(sub), 2)
                if ev.type == "operation.finished":
                    finished.append(ev)
        assert [(e.service_id, e.data.kind) for e in finished] == [
            ("cmd", "start"),
            ("cmd", "stop"),
        ]
        ops = await operations(c)
        assert [
            (o["kind"], o["trigger"], o["outcome"], o["final_state"]) for o in ops
        ] == [
            ("start", "manual", "ok", "ready"),
            ("stop", "manual", "ok", "cold"),
        ]


async def test_request_wake_and_idle_stop_are_recorded(tmp_path):
    m = Marker(tmp_path)
    async with file_client(
        tmp_path, text(m, idle_timeout_s=0.1), idle_check_interval_s=0.05
    ) as (c, app):
        await settle_boot(app)
        assert (await c.get("/services/cmd/x")).status_code == 200
        await wait_for(lambda: not m.up)
        await wait_for(lambda: len(app.state.runtime.history.operations("cmd")) == 2)
        ops = await operations(c)
    assert [(o["kind"], o["trigger"]) for o in ops] == [
        ("start", "request"),
        ("stop", "idle"),
    ]


async def test_restart(tmp_path):
    m = Marker(tmp_path)
    async with file_client(tmp_path, text(m)) as (c, app):
        await settle_boot(app)
        assert (await jpost(c, "/api/v1/services/cmd/start")).status_code == 200
        r = await jpost(c, "/api/v1/services/cmd/restart")
        assert r.status_code == 200, r.text
        assert r.json()["action"] == "restart" and r.json()["ok"]
        assert r.json()["service"]["state"] == "ready"
        assert (m.starts, m.stops) == (2, 1) and m.up
        await wait_for(lambda: len(app.state.runtime.history.operations("cmd")) == 3)
        ops = await operations(c)
    assert [(o["kind"], o["trigger"]) for o in ops] == [
        ("start", "manual"),
        ("stop", "manual"),
        ("start", "manual"),
    ]


async def test_failed_start_is_ok_false_without_output(tmp_path):
    m = Marker(tmp_path)
    async with file_client(tmp_path, text(m, start_exit=3)) as (c, app):
        await settle_boot(app)
        r = await jpost(c, "/api/v1/services/cmd/start")
        assert r.status_code == 200
        body = r.json()
        assert (body["ok"], body["pending"]) == (False, False)
        assert body["error"]["kind"] == "command_failed"
        assert body["error"]["exit_code"] == 3
        assert body["service"]["state"] == "failed"
        assert "secret-output" not in r.text
        await wait_for(lambda: app.state.runtime.history.operations("cmd"))
        ops = await operations(c)
    assert ops[0]["outcome"] == "error" and ops[0]["error"]["kind"] == "command_failed"


async def test_control_errors(tmp_path):
    m = Marker(tmp_path)
    async with file_client(tmp_path, text(m)) as (c, app):
        await settle_boot(app)
        for action in ("start", "stop", "restart"):
            r = await jpost(c, f"/api/v1/services/plain/{action}")
            assert r.status_code == 409 and r.json()["kind"] == "no_driver"
            r = await jpost(c, f"/api/v1/services/nope/{action}")
            assert r.status_code == 404 and r.json()["kind"] == "unknown_service"
        r = await c.get("/api/v1/services/nope/operations")
        assert r.status_code == 404

        await app.state.runtime.instance("cmd").lifecycle.aclose()
        r = await jpost(c, "/api/v1/services/cmd/start")
        assert r.status_code == 503 and r.json()["kind"] == "closed"


async def test_state_unknown_is_409(tmp_path):
    m = Marker(tmp_path)
    # status exits 2: neither running nor stopped (D18)
    async with file_client(tmp_path, text(m, status=["sh", "-c", "exit 2"])) as (
        c,
        app,
    ):
        lc = app.state.runtime.instance("cmd").lifecycle
        await wait_for(lambda: lc.last_observation is not None)
        await wait_for(lambda: lc.current_operation is None)
        r = await jpost(c, "/api/v1/services/cmd/start")
        assert r.status_code == 409 and r.json()["kind"] == "state_unknown"
        assert m.starts == 0


async def test_pending_after_the_bound_then_finishes(tmp_path):
    m = Marker(tmp_path)
    gate = tmp_path / "start.go"
    svc = text(m, start_gate=gate, start_timeout_s=0.2, command_timeout_s=10)
    async with file_client(tmp_path, svc) as (c, app):
        rt = app.state.runtime
        await settle_boot(app)
        rt.control_bound_s = lambda *_: 0.05
        with rt.events.subscribe() as sub:
            r = await jpost(c, "/api/v1/services/cmd/start")
            assert r.status_code == 202, r.text
            body = r.json()
            assert (body["ok"], body["pending"], body["error"]) == (False, True, None)
            assert body["service"]["current_operation"] == "start"

            gate.touch()  # the operation went on without the caller
            while True:
                ev = await asyncio.wait_for(anext(sub), 5)
                if ev.type == "operation.finished":
                    break
        assert (ev.data.kind, ev.data.trigger) == ("start", "manual")
        assert m.starts == 1


async def test_a_start_that_runs_out_answers_with_its_error_not_pending(tmp_path):
    # Readiness runs out at the start timeout, then the follow-up look (a slow
    # `status`) settles the start. The route's bound covers that look, so the
    # caller gets the start's error rather than 202 (even with no margin).
    status = ["sh", "-c", "sleep 0.3; exit 1"]
    svc = {
        "upstream": "http://cmd.test",
        "driver": "command",
        "readiness": "command",
        "start": ["true"],
        "stop": ["true"],
        "status": status,
        "stopped_exit_codes": [1],
        "start_timeout_s": 0.1,
        "command_timeout_s": 2,
    }
    async with file_client(tmp_path, services_yaml({"cmd": svc})) as (c, app):
        rt = app.state.runtime
        await settle_boot(app)
        rt.control_margin_s = 0
        r = await jpost(c, "/api/v1/services/cmd/start")
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["ok"], body["pending"]) == (False, False)
        assert body["error"]["kind"] == "start_timeout"
        assert body["service"]["state"] == "failed"


async def test_client_going_away_never_cancels_the_operation(tmp_path):
    m = Marker(tmp_path)
    gate = tmp_path / "start.go"
    async with file_client(tmp_path, text(m, start_gate=gate)) as (_, app):
        rt = app.state.runtime
        await settle_boot(app)
        caller = asyncio.create_task(rt.control("cmd", "start"))
        lc = rt.instance("cmd").lifecycle
        await wait_for(lambda: lc.current_operation == "start")
        caller.cancel()
        gate.touch()
        await wait_for(lambda: lc.state == "ready")
        assert m.up and m.starts == 1


async def test_force_stop_during_a_stream(tmp_path):
    m = Marker(tmp_path)
    up, release = gated_upstream()
    # Short command bounds: the drained stop below waits out its whole bound.
    svc = text(m, idle_timeout_s=None, command_timeout_s=1, stop_confirm_s=0.2)
    async with file_client(tmp_path, svc, up) as (c, app):
        rt = app.state.runtime
        await settle_boot(app)
        lc = rt.instance("cmd").lifecycle
        streaming = asyncio.create_task(c.get("/services/cmd/stream"))
        await wait_for(lambda: lc.in_flight == 1)

        # A drained stop waits for the stream; past its bound it's pending.
        rt.drain_wait_s, rt.control_margin_s = 0.0, 0.0
        r = await jpost(c, "/api/v1/services/cmd/stop")
        assert r.status_code == 202 and r.json()["pending"]
        assert lc.state == "stopping" and m.up and m.stops == 0

        # force escalates it: stopped with the stream still in flight.
        r = await jpost(c, "/api/v1/services/cmd/stop?force=true")
        assert r.status_code == 200 and r.json()["ok"], r.text
        assert r.json()["service"]["state"] == "cold"
        assert r.json()["service"]["in_flight"] == 1
        assert not m.up and m.stops == 1

        release.set()
        assert (await asyncio.wait_for(streaming, 5)).status_code == 200
        assert lc.in_flight == 0
        await wait_for(lambda: rt.history.operations("cmd"))
        ops = rt.history.operations("cmd")
    assert [(o.kind, o.force) for o in ops][-1] == ("stop", True)


async def test_removal_waits_for_operations_but_not_for_requests(tmp_path):
    m = Marker(tmp_path)
    gate = tmp_path / "start.go"
    up, stream_gate = gated_upstream()
    async with file_client(tmp_path, text(m, start_gate=gate), up) as (c, app):
        rt = app.state.runtime
        await settle_boot(app)
        old = rt.instance("cmd")

        async def delete():
            cfg = (await c.get("/api/v1/config")).json()
            return await jdelete(c, "/api/v1/config/services/cmd", cfg["revision"])

        async def re_add():
            cfg = (await c.get("/api/v1/config")).json()
            return await jput(
                c, "/api/v1/config/services/cmd", m.service(), cfg["revision"]
            )

        # A start is running: the instance would keep acting on its target.
        waking = asyncio.create_task(c.get("/services/cmd/x"))
        await wait_for(lambda: old.lifecycle.current_operation == "start")
        r = await delete()
        assert r.status_code == 409 and r.json()["services"] == ["cmd"]
        gate.touch()
        # Only a streaming request is left: removal is fine, it finishes on
        # the old instance.
        await wait_for(lambda: old.lifecycle.state == "ready")
        assert (await delete()).status_code == 200
        assert rt.instance("cmd") is None and rt.history.operations("cmd") == []
        # Re-adding it now would give the target a second owner with no leases
        # (whose idle stop could cut the stream).
        r = await re_add()
        assert r.status_code == 409 and r.json()["services"] == ["cmd"]
        stream_gate.set()
        assert (await waking).status_code == 200
        assert old.lifecycle.in_flight == 0
        assert (await re_add()).status_code == 200
        assert rt.instance("cmd") is not old


async def test_control_action_keeps_its_instance_through_a_config_edit(tmp_path):
    """Accepted control actions reserve their instance before any await: an
    edit that would replace or remove it is 409 until the action ends, and
    restart stops and starts the same instance."""
    m = Marker(tmp_path)
    gate = tmp_path / "stop.go"
    async with file_client(tmp_path, text(m, stop_gate=gate)) as (c, app):
        rt = app.state.runtime
        await settle_boot(app)
        await jpost(c, "/api/v1/services/cmd/start")
        inst = rt.instance("cmd")
        restarting = asyncio.create_task(jpost(c, "/api/v1/services/cmd/restart"))
        await wait_for(lambda: inst.reservations == 1)
        cfg = (await c.get("/api/v1/config")).json()
        moved = m.service(stop_gate=gate, env=["HOME"])  # lifecycle change
        r = await jput(c, "/api/v1/config/services/cmd", moved, cfg["revision"])
        assert r.status_code == 409
        r = await jdelete(c, "/api/v1/config/services/cmd", cfg["revision"])
        assert r.status_code == 409
        gate.touch()
        r = await restarting
        assert r.status_code == 200, r.text
        assert rt.instance("cmd") is inst and inst.reservations == 0
        assert [o["kind"] for o in await operations(c)][-2:] == ["stop", "start"]
        assert m.starts == 2 and m.stops == 1


async def test_a_reserved_instance_is_busy_before_its_operation_starts(tmp_path):
    # The gap between accepting a control action and its task claiming an
    # operation: a config edit must already see the instance as busy.
    m = Marker(tmp_path)
    m.path.touch()
    svc = m.service()
    async with file_client(tmp_path, services_yaml({"cmd": svc})) as (_, app):
        rt = app.state.runtime
        await settle_boot(app)
        inst = rt.instance("cmd")
        stopping = asyncio.create_task(rt.control("cmd", "stop"))
        await asyncio.sleep(0)  # control() ran up to its wait; task not yet run
        assert inst.lifecycle.current_operation is None and inst.reservations == 1
        moved = Registry.from_dict(
            {"services": {"cmd": {**svc, "upstream": "http://changed.test"}}}
        )
        commits = []
        with pytest.raises(ServiceBusyError):
            rt.instance_set.reconfigure(moved, lambda: commits.append(1))
        empty = Registry.from_dict({"services": {}})
        with pytest.raises(ServiceBusyError):
            rt.instance_set.reconfigure(empty, lambda: commits.append(1))
        assert commits == [] and rt.instance("cmd") is inst
        assert (await stopping).ok and inst.reservations == 0
        # Fine once it's done.
        rt.instance_set.reconfigure(moved, lambda: commits.append(1))
        assert commits == [1] and rt.instance("cmd") is not inst


async def test_a_pending_start_that_runs_no_operation_ends_with_action_finished(
    tmp_path,
):
    # `status` can't decide (exit 2) and, while `hold` exists, takes its time:
    # the route answers 202 while the observation runs. No start runs, so
    # nothing is recorded; watchers see the end as `action.finished` (D23).
    m = Marker(tmp_path)
    hold = tmp_path / "hold"
    status = ["sh", "-c", f'while [ -e "{hold}" ]; do sleep 0.02; done; exit 2']
    svc = m.service(status=status, start_timeout_s=0.03)
    async with file_client(tmp_path, services_yaml({"cmd": svc})) as (c, app):
        rt = app.state.runtime
        lc = rt.instance("cmd").lifecycle
        # Boot's look stays undecided (settle_boot waits for a decided state).
        await wait_for(lambda: lc.last_observation and lc.current_operation is None)
        assert lc.state == "unknown"
        rt.control_bound_s = lambda *_: 0.05
        hold.touch()
        with rt.events.subscribe() as sub:
            r = await jpost(c, "/api/v1/services/cmd/start")
            assert r.status_code == 202, r.text
            assert r.json()["pending"] and r.json()["error"] is None
            assert r.json()["service"]["current_operation"] == "observe"
            hold.unlink()
            seen = await until_action_finished(app, sub, r.json()["action_id"])
        assert "operation.finished" not in [name for name, _ in seen]
        end = seen[-1][1]["action"]
        # Still undecided after the observation: refused, as a 200 would be.
        assert (end["ok"], end["error"], end["refused"]) == (
            False,
            None,
            "state_unknown",
        )
        view = (await c.get("/api/v1/services/cmd")).json()
        assert view["state"] == "unknown" and view["current_operation"] is None
        assert view["last_observation"]["exit_code"] == 2
        assert await operations(c) == [] and m.starts == 0
        metrics = (await c.get("/api/v1/metrics")).json()["services"]
        assert "cmd" not in metrics  # no wake counted


async def test_a_pending_action_still_ends_if_its_service_is_removed_at_once(
    tmp_path,
):
    # The action ends, then a config write removes the service before the
    # stream renders anything: the instance's updates render as nothing, but
    # `action.finished` comes from the runtime and is still sent.
    m = Marker(tmp_path)
    hold = tmp_path / "hold"
    status = ["sh", "-c", f'while [ -e "{hold}" ]; do sleep 0.02; done; exit 2']
    svc = m.service(status=status, start_timeout_s=0.03)
    async with file_client(tmp_path, services_yaml({"cmd": svc})) as (c, app):
        rt = app.state.runtime
        inst = rt.instance("cmd")
        lc = inst.lifecycle
        await wait_for(lambda: lc.last_observation and lc.current_operation is None)
        rt.control_bound_s = lambda *_: 0.05
        hold.touch()
        with rt.events.subscribe() as sub:
            r = await jpost(c, "/api/v1/services/cmd/start")
            assert r.status_code == 202, r.text
            hold.unlink()
            await wait_for(lambda: inst.reservations == 0)
            cfg = (await c.get("/api/v1/config")).json()
            r2 = await jdelete(c, "/api/v1/config/services/cmd", cfg["revision"])
            assert r2.status_code == 200, r2.text
            seen = await until_action_finished(app, sub, r.json()["action_id"])
        assert [name for name, _ in seen] == ["action.finished"]
        assert seen[0][1]["action"]["refused"] == "state_unknown"


async def test_a_pending_restart_ends_after_its_start_not_between_phases(tmp_path):
    # Between a restart's stop and its start no operation runs; the action
    # isn't over until the start has finished.
    m = Marker(tmp_path)
    m.path.touch()
    gate = tmp_path / "stop.go"
    async with file_client(tmp_path, text(m, stop_gate=gate)) as (c, app):
        rt = app.state.runtime
        await settle_boot(app)
        rt.control_bound_s = lambda *_: 0.05
        with rt.events.subscribe() as sub:
            r = await jpost(c, "/api/v1/services/cmd/restart")
            assert r.status_code == 202, r.text
            gate.touch()
            seen = await until_action_finished(app, sub, r.json()["action_id"])
        kinds = [p["operation"]["kind"] for n, p in seen if n == "operation.finished"]
        assert kinds == ["stop", "start"]
        assert seen[-1][1]["action"]["ok"] is True and m.starts == 1


async def test_starting_a_ready_service_is_ok_and_records_nothing(tmp_path):
    m = Marker(tmp_path)
    m.path.touch()
    async with file_client(tmp_path, services_yaml({"cmd": m.service()})) as (c, app):
        await settle_boot(app)
        assert app.state.runtime.instance("cmd").lifecycle.state == "ready"
        r = await jpost(c, "/api/v1/services/cmd/start")
        assert r.status_code == 200, r.text
        assert r.json()["ok"] and r.json()["service"]["state"] == "ready"
        assert await operations(c) == [] and m.starts == 0


# --- keeping a service off (D34) ---


async def test_a_held_service_refuses_requests_until_resumed(tmp_path):
    m = Marker(tmp_path)
    async with file_client(tmp_path, text(m)) as (c, app):
        await settle_boot(app)
        assert (await c.get("/services/cmd/")).status_code == 200
        r = await jpost(c, "/api/v1/services/cmd/stop?hold=true")
        assert r.json()["ok"] and r.json()["service"]["held"] is True
        assert not m.up

        await asyncio.sleep(0)  # the stop's own events are out
        with app.state.runtime.events.subscribe() as sub:
            r = await c.get("/services/cmd/")
            assert r.status_code == 503 and r.json()["kind"] == "held"
            # A client that keeps polling must not fill the event stream.
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(anext(sub), 0.1)
        assert m.starts == 1

        r = await jpost(c, "/api/v1/services/cmd/resume")
        assert r.status_code == 200 and r.json()["held"] is False
        assert r.json()["state"] == "cold" and m.starts == 1
        assert (await c.get("/services/cmd/")).status_code == 200
        assert m.starts == 2


@pytest.mark.parametrize("action", ["start", "restart"])
async def test_a_manual_start_ends_a_hold(tmp_path, action):
    m = Marker(tmp_path)
    async with file_client(tmp_path, text(m)) as (c, app):
        await settle_boot(app)
        await jpost(c, "/api/v1/services/cmd/stop?hold=true")  # already cold
        r = await jpost(c, f"/api/v1/services/cmd/{action}")
        assert r.json()["ok"] and r.json()["service"]["held"] is False
        assert (await c.get("/services/cmd/")).status_code == 200


async def test_requests_are_refused_while_a_held_stop_runs(tmp_path):
    m = Marker(tmp_path)
    gate = tmp_path / "gate"
    async with file_client(tmp_path, text(m, stop_gate=gate)) as (c, app):
        await settle_boot(app)
        await jpost(c, "/api/v1/services/cmd/start")
        stop = asyncio.create_task(jpost(c, "/api/v1/services/cmd/stop?hold=true"))
        await wait_for(lambda: m.stops == 1)
        r = await asyncio.wait_for(c.get("/services/cmd/"), 1)
        assert r.json()["kind"] == "held"
        gate.touch()
        assert (await stop).json()["ok"]


async def test_a_config_edit_keeps_the_hold(tmp_path):
    m = Marker(tmp_path)
    async with file_client(tmp_path, text(m)) as (c, app):
        await settle_boot(app)
        await jpost(c, "/api/v1/services/cmd/stop?hold=true")
        before = app.state.runtime.instance("cmd")
        revision = (await c.get("/api/v1/config")).json()["revision"]
        body = m.service(command_timeout_s=7, status=["test", "-f", str(m.path)])
        r = await jput(c, "/api/v1/config/services/cmd", body, revision)
        assert r.status_code == 200, r.text
        after = app.state.runtime.instance("cmd")
        assert after is not before and after.lifecycle.held


async def test_only_a_managed_service_can_be_held(tmp_path):
    async with file_client(tmp_path, text(Marker(tmp_path))) as (c, _app):
        for path in ("plain/stop?hold=true", "plain/resume"):
            r = await jpost(c, f"/api/v1/services/{path}")
            assert r.status_code == 409 and r.json()["kind"] == "no_driver"
        assert (await jpost(c, "/api/v1/services/nope/resume")).status_code == 404
