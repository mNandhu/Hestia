"""Values chosen for a service's commands (D41)."""

import asyncio
import json

import httpx
import pytest

from hestia.services.instance_set import ServiceBusyError
from hestia.services.registry import Registry, RegistryError, fill_in

from command_service import wait_for
from fake_upstream import FakeUpstream

NAV = {"Accept": "text/html", "Sec-Fetch-Mode": "navigate"}
PICK = {"Origin": "http://hestia.test", "Sec-Fetch-Site": "same-origin"}
GPU = {"label": "GPU", "default": 1, "choices": [0, 1]}


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


class Box:
    """A service that notes what each command was given."""

    def __init__(self, tmp_path):
        self.dir = tmp_path / "box"
        self.dir.mkdir()

    def config(self, **over) -> dict:
        def sh(script, *args):
            return ["sh", "-c", f'cd "{self.dir}"; {script}', "sh", *args]

        note = '[ -e broken ] && exit 7; echo "$0 $*" >> log; '
        body = {
            "upstream": "http://cmd.test",
            "driver": "command",
            "readiness": "command",
            "arguments": {"gpu": GPU, "size": {"default": "small"}},
            "start": sh(f"set -- start $*; {note} touch up", "{gpu}", "{size}"),
            "stop": sh(f"set -- stop $*; {note} rm -f up", "{gpu}"),
            "status": sh("test -e up"),
            "logs": ["echo", "gpu {gpu} {other}"],
            "stopped_exit_codes": [1],
            "start_timeout_s": 5,
            "stop_confirm_s": 1,
            "command_timeout_s": 5,
            **over,
        }
        return {"services": {"cmd": body}}

    @property
    def ran(self) -> list[str]:
        log = self.dir / "log"
        lines = log.read_text().splitlines() if log.exists() else []
        return [line.removeprefix("sh ") for line in lines]


def upstream():
    return FakeUpstream(lambda r: httpx.Response(200, text="the app"))


async def settled(app):
    inst = app.state.runtime.instance("cmd")
    await inst.lifecycle.reconcile()
    return inst


async def put(c, **values):
    return await c.put("/api/v1/services/cmd/arguments", json={"arguments": values})


def test_only_declared_names_are_filled_in():
    values = {"gpu": "{node}", "node": "a"}
    argv = ["{node}:{gpu}", "{{.State}} ${HOME} {x}"]
    assert fill_in(argv, values) == ["a:{node}", "{{.State}} ${HOME} {x}"]


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"node": GPU}, "not 'node'"),
        ({"GPU": GPU}, "names must be"),
        ({"gpu": {}}, "needs choices or a default"),
        ({"gpu": {"choices": [0, 0]}}, "twice"),
        ({"gpu": {"choices": [0], "default": 2}}, "one of the choices"),
        ({"gpu": {"default": ""}}, "1 to 255"),
        ({"gpu": {"default": "a\nb"}}, "control characters"),
        ({"gpu": {"default": "1", "ask": True}}, "ask needs choices"),
        ({"gpu": GPU, "unused": GPU}, "start must contain {unused}"),
    ],
)
def test_bad_definitions(box, arguments, message):
    with pytest.raises(RegistryError, match=message):
        Registry.from_dict(box.config(arguments=arguments))


def test_the_first_choice_is_the_default():
    svc = {"upstream": "http://x.test", "driver": "process", "run": ["x", "{a}"]}
    r = Registry.from_dict({"services": {"x": {**svc, "arguments": {"a": GPU}}}})
    assert r.get("x").arguments["a"].initial == "1"
    first = {"a": {"choices": ["p", "q"]}}
    r = Registry.from_dict({"services": {"x": {**svc, "arguments": first}}})
    assert r.get("x").arguments["a"].initial == "p"


async def test_values_reach_the_commands_and_survive_a_restart(
    make_client, box, tmp_path
):
    async with make_client(upstream(), box.config()) as (c, app):
        await settled(app)
        view = (await c.get("/api/v1/services/cmd")).json()
        assert view["arguments"][0] == {
            "name": "gpu",
            "label": "GPU",
            "value": "1",
            "default": "1",
            "choices": ["0", "1"],
        }
        assert view["arguments_locked"] is False
        r = await put(c, gpu="0")
        assert r.status_code == 200 and r.json()["arguments"][0]["value"] == "0"
        await c.get("/services/cmd/")
        logs = (await c.get("/api/v1/services/cmd/logs")).json()
        assert logs["output"] == "gpu 0 {other}"
        await c.post("/api/v1/services/cmd/stop")
        assert box.ran == ["start 0 small", "stop 0"]
    saved = json.loads((tmp_path / "hestia.state.json").read_text())
    assert saved == {"nodes": {}, "arguments": {"cmd": {"gpu": "0"}}}
    async with make_client(upstream(), box.config()) as (c, _):
        view = (await c.get("/api/v1/services/cmd")).json()
        assert [a["value"] for a in view["arguments"]] == ["0", "small"]
    # A value that is no longer a choice: back to the default.
    gone = {"gpu": {"choices": ["1", "2"]}}
    config = box.config(arguments=gone)
    async with make_client(upstream(), config) as (c, _):
        view = (await c.get("/api/v1/services/cmd")).json()
        assert view["arguments"][0]["value"] == "1"


async def test_while_up_only_a_restart_changes_them(make_client, box):
    async with make_client(upstream(), box.config()) as (c, app):
        await settled(app)
        await c.post("/api/v1/services/cmd/start")
        r = await put(c, gpu="0")
        assert (r.status_code, r.json()["kind"]) == (409, "arguments_in_use")
        assert (await put(c, gpu="1")).status_code == 200  # as it runs
        r = await c.post(
            "/api/v1/services/cmd/restart", json={"arguments": {"gpu": "0"}}
        )
        assert r.json()["ok"] and r.json()["service"]["arguments"][0]["value"] == "0"
        # Stopped as it was started, then started anew.
        assert box.ran == ["start 1 small", "stop 1", "start 0 small"]


@pytest.mark.parametrize(
    "values",
    [
        {"gpu": "2"},
        {"nope": "1"},
        {"size": ""},
        {"size": "-rf"},
        {"size": "a b"},
        {"size": "$(id)"},
        {"size": "a;b"},
        {"size": "a\n"},
        {"size": "x" * 256},
    ],
)
async def test_values_that_are_refused(make_client, box, values):
    async with make_client(upstream(), box.config()) as (c, app):
        await settled(app)
        for r in (
            await put(c, **values),
            await c.post("/api/v1/services/cmd/restart", json={"arguments": values}),
        ):
            assert (r.status_code, r.json()["kind"]) == (400, "bad_argument")
        assert box.ran == []


async def test_other_values_end_the_backoff(make_client, box):
    (box.dir / "broken").touch()
    async with make_client(upstream(), box.config()) as (c, app):
        await settled(app)
        assert (await c.get("/services/cmd/")).json()["kind"] == "start_failed"
        assert (await put(c, gpu="1")).json()["cooldown_s"] > 0  # the same ones
        r = (await put(c, gpu="0", size="big/v1.5")).json()
        assert r["state"] == "cold" and not r["cooldown_s"]
        (box.dir / "broken").unlink()
        assert (await c.get("/services/cmd/")).status_code == 200
        assert box.ran == ["start 0 big/v1.5"]


async def test_an_edit_cannot_change_what_it_runs_with(make_client, box):
    async with make_client(upstream(), box.config()) as (c, app):
        await settled(app)
        await c.post("/api/v1/services/cmd/start")
        instances = app.state.runtime.instance_set

        def edit(gpu):
            config = box.config(arguments={"gpu": gpu, "size": {"default": "small"}})
            instances.reconfigure(Registry.from_dict(config), lambda: None)

        for gpu in ({"choices": ["0", "2"]}, {**GPU, "default": 0}):
            with pytest.raises(ServiceBusyError):
                edit(gpu)
        edit({"choices": ["1", "2"]})
        inst = await settled(app)
        assert inst.lifecycle.state == "ready"
        assert inst.arguments.values["gpu"] == "1"


async def test_the_process_driver_takes_them(make_client, box):
    run = ["sh", "-c", f'echo "$0" >> "{box.dir}/log"; exec sleep 30', "{gpu}"]
    config = {
        "services": {
            "cmd": {
                "upstream": "http://cmd.test",
                "driver": "process",
                "readiness": "none",
                "arguments": {"gpu": GPU},
                "run": run,
                "stop_confirm_s": 1,
            }
        }
    }
    async with make_client(upstream(), config) as (c, app):
        await settled(app)
        await put(c, gpu="0")
        assert (await c.post("/api/v1/services/cmd/start")).json()["ok"]
        await wait_for(lambda: box.ran == ["0"])


# --- the starting-up page ---


@pytest.fixture
def web(tmp_path):
    d = tmp_path / "web" / "_hestia"
    d.mkdir(parents=True)
    (d / "wake.html").write_text("page")
    return d.parent


async def status_of(c):
    return (await c.get("/_hestia/status/cmd")).json()


async def pick(c, body):
    return await c.post("/_hestia/start/cmd", json=body, headers=PICK)


def asking(box):
    ask = {"gpu": {**GPU, "ask": True}, "size": {"default": "small"}}
    return box.config(arguments=ask)


async def test_the_page_asks_for_the_marked_ones(make_client, box, web):
    async with make_client(upstream(), asking(box), web_dir=web) as (c, app):
        inst = await settled(app)
        assert (await c.get("/services/cmd/", headers=NAV)).status_code == 503
        s = await status_of(c)
        assert s["nodes"] is None and s["waking"] is False
        assert s["arguments"] == [
            {"name": "gpu", "label": "GPU", "value": "1", "choices": ["0", "1"]}
        ]
        for body in (
            {"arguments": {"gpu": "2"}},
            {"arguments": {"gpu": ["0"]}},
            {"arguments": {"size": "big"}},  # not asked for here
            {"arguments": ["gpu"]},
            {"node": "a", "arguments": {}},
        ):
            assert (await pick(c, body)).status_code == 400
        assert box.ran == []

        assert (await pick(c, {"arguments": {"gpu": "0"}})).status_code == 202
        await wait_for(lambda: inst.lifecycle.state == "ready")
        assert box.ran == ["start 0 small"]
        assert (await status_of(c))["arguments"] is None


async def test_other_requests_use_the_last_values(make_client, box, web):
    async with make_client(upstream(), asking(box), web_dir=web) as (c, app):
        await settled(app)
        assert (await c.get("/services/cmd/")).text == "the app"
        assert box.ran == ["start 1 small"]


async def test_a_restart_during_a_start_begins_again_with_new_values(make_client, box):
    slow = box.config()
    slow["services"]["cmd"]["start"][2] += '; [ "$2" = 0 ] || sleep 30'
    async with make_client(upstream(), slow) as (c, app):
        await settled(app)
        waiting = asyncio.create_task(c.get("/services/cmd/"))
        await wait_for(lambda: box.ran == ["start 1 small"])
        r = await c.post(
            "/api/v1/services/cmd/restart", json={"arguments": {"gpu": "0"}}
        )
        assert r.json()["ok"]
        assert (await waiting).text == "the app"
        assert box.ran == ["start 1 small", "stop 1", "start 0 small"]
