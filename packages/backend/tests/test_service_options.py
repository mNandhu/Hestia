"""A command that decides node and arguments before a start (D43)."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from hestia.services.command_runner import CommandRunner
from hestia.services.registry import FIELD_TIERS, Registry, RegistryError
from hestia.services.service_arguments import Choice

from command_service import wait_for
from fake_upstream import FakeUpstream

NAV = {"Accept": "text/html", "Sec-Fetch-Mode": "navigate"}
PICK = {"Origin": "http://hestia.test", "Sec-Fetch-Site": "same-origin"}
URL = "/api/v1/services/cmd"
GPU = {"label": "GPU", "choices": [0, 1]}
TWO = """node=b
gpu=1
reason=21.4 GB free

node=a
gpu=0
reason=9.8 GB free
"""


class Farm:
    """A service on nodes a, b and c that notes each command it was given. What
    `choose` prints is in the file `answer`; it exits with the code in `exit`."""

    def __init__(self, tmp_path: Path):
        self.dir = tmp_path / "farm"
        self.dir.mkdir()
        self.answer(TWO)

    def answer(self, text: str, exit_code: int = 0) -> None:
        (self.dir / "answer").write_text(text)
        (self.dir / "exit").write_text(str(exit_code))

    def sh(self, script: str, *args: str) -> list[str]:
        return ["sh", "-c", f'cd "{self.dir}"; {script}', "sh", *args]

    def config(self, **over) -> dict:
        body = {
            "upstream": "http://cmd.test",
            "driver": "command",
            "readiness": "command",
            "nodes": ["a", "b", "c"],
            "arguments": {"gpu": GPU},
            "choose": self.sh(
                "echo choose >> log; while [ -e gate ]; do sleep 0.02; done;"
                ' echo warning >&2; cat answer; exit "$(cat exit)"'
            ),
            "start": self.sh(
                'echo "start $1 $2" >> log; [ -e broken ] && exit 7; touch "$1.up"',
                "{node}",
                "{gpu}",
            ),
            "stop": self.sh(
                'echo "stop $1 $2" >> log; rm -f "$1.up"', "{node}", "{gpu}"
            ),
            "status": self.sh('test -e "$1.up"', "{node}"),
            "stopped_exit_codes": [1],
            "start_timeout_s": 5,
            "stop_confirm_s": 1,
            "command_timeout_s": 5,
            **over,
        }
        return {"services": {"cmd": {k: v for k, v in body.items() if v is not None}}}

    @property
    def ran(self) -> list[str]:
        log = self.dir / "log"
        return log.read_text().splitlines() if log.exists() else []

    def forget(self) -> None:
        (self.dir / "log").unlink(missing_ok=True)


@pytest.fixture
def farm(tmp_path):
    return Farm(tmp_path)


@pytest.fixture
def web(tmp_path):
    d = tmp_path / "web" / "_hestia"
    d.mkdir(parents=True)
    (d / "wake.html").write_text("page")
    return d.parent


def upstream():
    return FakeUpstream(lambda r: httpx.Response(200, text="the app"))


async def settled(app):
    inst = app.state.runtime.instance("cmd")
    await inst.lifecycle.reconcile()
    return inst


async def view_of(c) -> dict:
    return (await c.get(URL)).json()


def values(view: dict) -> tuple:
    return view["node"], view["arguments"][0]["value"]


# --- definition ---


@pytest.mark.parametrize(
    "over, message",
    [
        ({"choose": []}, "non-empty list"),
        ({"nodes": None, "arguments": None, "start": ["x"]}, "choose needs nodes or"),
        ({"arguments": {"reason": GPU}, "start": ["x", "{node}{reason}"]}, "'reason'"),
        ({"nodes": None, "status": None, "readiness": "tcp"}, "needs a status"),
    ],
)
def test_bad_definitions(farm, over, message):
    with pytest.raises(RegistryError, match=message):
        Registry.from_dict(farm.config(**over))


def test_it_is_a_command_only_the_top_tier_edits():
    assert FIELD_TIERS["choose"] == "exec"
    svc = {"upstream": "http://x.test", "driver": "docker", "container": "x"}
    with pytest.raises(RegistryError, match="only applies with driver"):
        Registry.from_dict({"services": {"x": {**svc, "choose": ["x"]}}})


def test_later_choices_win():
    auto = Choice(how="automatic")
    pin = Choice("a", {"gpu": "1"})
    assert auto and not Choice()
    assert pin.then(auto) == auto
    assert auto.then(pin) == pin
    assert pin.then(Choice()) == pin
    assert pin.then(Choice("b")) == Choice("b", {"gpu": "1"})


# --- what the command prints ---


async def test_reading_the_output(make_client, farm):
    async with make_client(upstream(), farm.config()) as (_, app):
        parse = (await settled(app)).options.parse
        options, note = parse(
            "\n\n reason = two of four free\n\nnode=b\r\n gpu = 1 \nreason=a=b\n\n\n"
            "gpu=0\n\nnode=b\ngpu=1\nreason=again\n"
        )
        assert note == "two of four free"
        assert [(o.label, o.reason) for o in options] == [
            ("b, GPU 1", "a=b"),
            ("GPU 0", None),
        ]
        assert parse("") == ((), None)
        long = parse("node=a\nreason=\x1b[31m" + "x" * 500)[0][0].reason
        assert len(long) == 200 and long.startswith("xxx") and long.endswith("…")


@pytest.mark.parametrize(
    "output, message",
    [
        ("hello there", "line 1: not name=value"),
        ("node=z", "not one of the service's nodes"),
        ("node=a\ngpu=7", "not one of its choices"),
        ("node=a\nhunter2=1", "no argument 'hunter2'"),
        ("node=a\ngpu=1\nnode=b", "line 3: a name given twice"),
        ("node=a\n" * 5000, "too much of it"),
    ],
)
async def test_unusable_output_fails_the_start(make_client, farm, output, message):
    farm.answer(output)
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        r = await c.get("/services/cmd/")
        assert r.status_code == 503
        assert r.json()["error"] == {"kind": "choose_failed", "exit_code": None}
        assert "hunter2" not in r.text  # nothing it printed (D16)
        error = (await view_of(c))["last_error"]
        assert error["kind"] == "choose_failed" and message in error["message"]
        assert farm.ran == ["choose"]


# --- deciding ---


async def test_the_first_option_is_started(make_client, farm):
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        assert (await view_of(c))["automatic"] is True
        assert (await c.get("/services/cmd/")).text == "the app"
        view = await view_of(c)
        assert values(view) == ("b", "1")
        assert view["choice_reason"] == "21.4 GB free"

        # Stopped where it was started; asked again for the next start.
        await c.post(URL + "/stop")
        farm.answer("node=c\ngpu=0")
        await c.post(URL + "/start")
        assert farm.ran == [
            "choose",
            "start b 1",
            "stop b 1",
            "choose",
            "start c 0",
        ]
        assert (await view_of(c))["choice_reason"] is None

        ops = (await c.get(URL + "/operations")).json()
        ops = ops["operations"] if isinstance(ops, dict) else ops
        by_age = sorted(ops, key=lambda o: o["started_at"])
        assert by_age[0]["choice"] == {
            "label": "b, GPU 1",
            "node": "b",
            "arguments": {"gpu": "1"},
            "reason": "21.4 GB free",
        }
        assert by_age[1]["choice"] is None  # a stop
        assert by_age[2]["choice"]["label"] == "c, GPU 0"


async def test_a_copy_that_already_runs_is_left_alone(make_client, farm):
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        (farm.dir / "c.up").touch()
        await c.post(URL + "/start")
        view = await view_of(c)
        assert view["node"] == "c" and view["choice_reason"] is None
        assert farm.ran == []


async def test_no_option_keeps_the_last_choice(make_client, farm):
    farm.answer("reason=nothing answered, keeping the last one")
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        assert (await c.post(URL + "/start")).json()["ok"]
        assert farm.ran == ["choose", "start a 0"]
        view = await view_of(c)
        assert view["choice_reason"] == "nothing answered, keeping the last one"


async def test_a_failure_fails_the_start_and_says_why(make_client, farm):
    farm.answer("reason=No GPU has 8 GB free\nsecret-output", 3)
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        r = await c.get("/services/cmd/")
        assert r.json()["error"] == {"kind": "choose_failed", "exit_code": 3}
        assert "GB free" not in r.text and "secret" not in r.text
        view = await view_of(c)
        assert view["state"] == "failed" and view["cooldown_s"] > 0
        assert view["last_error"]["message"] == "No GPU has 8 GB free"
        assert "secret" not in json.dumps(view)
        # What it printed, stderr too, without running it again.
        read = (await c.get(URL + "/options", params={"run": "false"})).json()
        assert read["error"]["exit_code"] == 3 and read["note"] == (
            "No GPU has 8 GB free"
        )
        assert "secret-output" in read["output"] and "warning" in read["output"]
        assert farm.ran == ["choose"]


async def test_a_missing_or_slow_command(make_client, farm, monkeypatch):
    config = farm.config(choose=["/no/such/thing"])
    async with make_client(upstream(), config) as (c, app):
        await settled(app)
        r = (await c.post(URL + "/start")).json()
        assert r["error"]["kind"] == "choose_failed"
        assert r["service"]["problems"][0]["purpose"] == "choose"
    monkeypatch.setattr("hestia.services.driver_command.CHOOSE_TIMEOUT_S", 0.2)
    (farm.dir / "gate").touch()
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        r = (await c.post(URL + "/start")).json()
        assert "did not finish in time" in r["error"]["message"]
        assert r["service"]["state"] == "failed"  # nothing launched, no look


async def test_a_start_can_be_stopped_while_it_chooses(make_client, farm):
    (farm.dir / "gate").touch()
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        start = asyncio.create_task(c.post(URL + "/start"))
        await wait_for(lambda: farm.ran == ["choose"])
        assert (await c.post(URL + "/stop")).json()["ok"]
        assert (await start).json()["kind"] == "start_cancelled"
        assert farm.ran == ["choose", "stop a 0"]


async def test_only_arguments(make_client, farm):
    """Without nodes; also: a copy that runs keeps the values it has."""
    farm.answer("gpu=1\nreason=idle")
    up = farm.dir / "up"
    config = farm.config(
        nodes=None,
        start=farm.sh('echo "start $1" >> log; touch up', "{gpu}"),
        stop=farm.sh('echo "stop $1" >> log; rm -f up', "{gpu}"),
        status=["test", "-e", str(up)],
    )
    async with make_client(upstream(), config) as (c, app):
        inst = await settled(app)
        await c.post(URL + "/start")
        await c.post(URL + "/stop")
        assert farm.ran == ["choose", "start 1", "stop 1"]
        farm.answer("gpu=0")
        up.touch()
        await inst.driver.start(asyncio.get_running_loop().time() + 5)
        assert farm.ran[3:] == ["start 1"]


async def test_the_process_driver(make_client, farm):
    farm.answer("gpu=1")
    run = ["sh", "-c", f'echo "run $0" >> "{farm.dir}/log"; exec sleep 30', "{gpu}"]
    drop = dict.fromkeys(["start", "stop", "status", "nodes", "stopped_exit_codes"])
    config = farm.config(**drop, driver="process", readiness="none", run=run)
    async with make_client(upstream(), config) as (c, app):
        await settled(app)
        assert (await c.post(URL + "/start")).json()["ok"]
        await wait_for(lambda: farm.ran == ["choose", "run 1"])


# --- pinning ---


@pytest.mark.parametrize(
    "path, body",
    [
        ("/choice", {"node": "c", "arguments": {"gpu": "1"}}),
        ("/node", {"node": "c"}),
        ("/arguments", {"arguments": {"gpu": "1"}}),
    ],
)
async def test_a_choice_pins_until_automatic(make_client, farm, tmp_path, path, body):
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        r = await c.put(URL + path, json=body)
        assert r.status_code == 200 and r.json()["automatic"] is False
        await c.post(URL + "/start")
        assert farm.ran[0].startswith("start") and "choose" not in farm.ran
        assert (await view_of(c))["choice_reason"] is None
    state = json.loads((tmp_path / "hestia.state.json").read_text())
    assert state["pinned"] == ["cmd"]
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        assert (await view_of(c))["automatic"] is False
        # Allowed while it runs: it counts from the next start.
        r = await c.put(URL + "/choice", json={"automatic": True})
        assert r.json()["automatic"] is True and r.json()["state"] == "ready"
        farm.forget()
        assert (await c.post(URL + "/restart")).json()["ok"]
        assert farm.ran[1:] == ["choose", "start b 1"]
    assert "pinned" not in json.loads((tmp_path / "hestia.state.json").read_text())


async def test_a_restart_with_values_pins(make_client, farm):
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        await c.post(URL + "/start")
        body = {"node": "a", "arguments": {"gpu": "0"}}
        r = await c.put(URL + "/choice", json=body)
        assert (r.status_code, r.json()["kind"]) == (409, "node_in_use")
        r = await c.post(
            URL + "/restart", params={"node": "a"}, json={"arguments": {"gpu": "0"}}
        )
        assert r.json()["service"]["automatic"] is False
        assert farm.ran == ["choose", "start b 1", "stop b 1", "start a 0"]


async def test_choices_that_are_refused(make_client, farm):
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        for body in ({}, {"automatic": True, "node": "a"}):
            assert (await c.put(URL + "/choice", json=body)).status_code == 422
        r = await c.put(URL + "/choice", json={"node": "z"})
        assert (r.status_code, r.json()["kind"]) == (400, "unknown_node")
        assert (await view_of(c))["automatic"] is True
    async with make_client(upstream(), farm.config(choose=None)) as (c, app):
        await settled(app)
        view = await view_of(c)
        assert view["automatic"] is None and view["choice_reason"] is None
        r = await c.put(URL + "/choice", json={"automatic": True})
        assert (r.status_code, r.json()["kind"]) == (409, "no_choose")
        r = await c.get(URL + "/options")
        assert (r.status_code, r.json()["kind"]) == (404, "no_choose")


# --- looking at the options ---


async def test_looking_is_shared_and_wakes_nothing(make_client, farm):
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        r = await c.get(URL + "/options", params={"run": "false"})
        assert (r.status_code, r.json()["kind"]) == (404, "no_options")
        (farm.dir / "gate").touch()
        looks = [asyncio.create_task(c.get(URL + "/options")) for _ in range(3)]
        await wait_for(lambda: farm.ran == ["choose"])
        (farm.dir / "gate").unlink()
        for r in await asyncio.gather(*looks):
            labels = [(o["label"], o["reason"]) for o in r.json()["options"]]
            assert labels == [("b, GPU 1", "21.4 GB free"), ("a, GPU 0", "9.8 GB free")]
            assert r.json()["output"] == "" and r.json()["error"] is None
        assert farm.ran == ["choose"]
        view = await view_of(c)
        assert view["state"] == "cold" and values(view) == ("a", "0")
        await c.get(URL + "/options")  # asked again: fresh
        assert farm.ran == ["choose"] * 2


async def test_closing_ends_a_look(make_client, farm):
    (farm.dir / "gate").touch()
    async with make_client(upstream(), farm.config()) as (_, app):
        inst = await settled(app)
        task = app.state.runtime.options_soon(inst, 0)
        await wait_for(lambda: farm.ran == ["choose"])
    assert task.cancelled()


async def test_stderr_can_be_kept_apart(tmp_path):
    runner = CommandRunner(2)
    argv = ["sh", "-c", "echo out; echo err >&2"]
    run = {"env": {"PATH": "/usr/bin:/bin"}, "cwd": tmp_path, "timeout_s": 5}
    apart = await runner.run(argv, **run, purpose="choose", split_stderr=True)
    assert (apart.output_tail, apart.stderr_tail) == ("out\n", "err\n")
    joined = await runner.run(argv, **run, purpose="choose")
    assert (joined.output_tail, joined.stderr_tail) == ("out\nerr\n", "")


# --- the starting-up page ---


async def status_of(c) -> dict:
    return (await c.get("/_hestia/status/cmd")).json()


async def offered(c) -> dict:
    """The options once the page has them."""
    for _ in range(300):
        options = (await status_of(c))["options"]
        if options is not None and not options["checking"]:
            return options
        await asyncio.sleep(0.01)
    raise AssertionError("no options")


async def pick(c, **body):
    return await c.post("/_hestia/start/cmd", json=body, headers=PICK)


async def test_the_page_decides_by_itself_unless_it_asks(make_client, farm, web):
    (farm.dir / "gate").touch()
    async with make_client(upstream(), farm.config(), web_dir=web) as (c, app):
        inst = await settled(app)
        assert (await c.get("/services/cmd/", headers=NAV)).status_code == 503
        await wait_for(lambda: farm.ran == ["choose"])
        s = await status_of(c)
        assert s["options"] is None and s["chosen"] is None
        (farm.dir / "gate").unlink()
        await wait_for(lambda: inst.lifecycle.state == "ready")
        assert farm.ran == ["choose", "start b 1"]


async def test_the_page_offers_the_options(make_client, farm, web):
    config = farm.config(ask_node=True)
    async with make_client(upstream(), config, web_dir=web) as (c, app):
        inst = await settled(app)
        await c.get("/services/cmd/", headers=NAV)
        options = await offered(c)
        assert [o["label"] for o in options["list"]] == ["b, GPU 1", "a, GPU 0"]
        assert [o["same"] for o in options["list"]] == [False, True]
        s = await status_of(c)
        # Asked for as a whole: the argument has no `ask` of its own.
        assert s["nodes"] == ["a", "b", "c"] and s["arguments"][0]["name"] == "gpu"
        await c.get("/services/cmd/", headers=NAV)  # reloaded: shared
        assert farm.ran == ["choose"]

        for body in ({"node": "z"}, {"node": "a", "arguments": {"gpu": "9"}}):
            assert (await pick(c, **body)).status_code == 400
        assert (await pick(c, node="a", arguments={"gpu": "0"})).status_code == 202
        await wait_for(lambda: inst.lifecycle.state == "ready")
        assert farm.ran == ["choose", "start a 0"]  # not asked again
        view = await view_of(c)
        assert view["automatic"] is True and view["choice_reason"] == "9.8 GB free"

        # The pick was for that start only.
        await c.post(URL + "/stop")
        farm.forget()
        assert (await c.get("/services/cmd/")).text == "the app"
        assert farm.ran == ["choose", "start b 1"]


async def test_the_page_asks_again_with_fresh_options(make_client, farm, web):
    (farm.dir / "broken").touch()
    config = farm.config(ask_node=True)
    async with make_client(upstream(), config, web_dir=web) as (c, app):
        inst = await settled(app)
        await c.get("/services/cmd/", headers=NAV)
        await offered(c)
        await pick(c, node="c", arguments={"gpu": "1"})  # not among the options
        await wait_for(lambda: inst.lifecycle.state == "failed")
        farm.answer("node=c\ngpu=1")
        # The open page polls: one new look, not one per poll.
        options = await offered(c)
        for _ in range(5):
            await status_of(c)
        assert [(o["label"], o["same"]) for o in options["list"]] == [
            ("c, GPU 1", True)
        ]
        assert farm.ran == ["choose", "start c 1", "choose"]


async def test_the_page_when_the_command_fails(make_client, farm, web):
    farm.answer("reason=No GPU answered\nsecret-output", 1)
    config = farm.config(ask_node=True)
    async with make_client(upstream(), config, web_dir=web) as (c, app):
        inst = await settled(app)
        await c.get("/services/cmd/", headers=NAV)
        options = await offered(c)
        assert options == {
            "checking": False,
            "failed": True,
            "note": "No GPU answered",
            "list": [],
        }
        assert "secret" not in json.dumps(await status_of(c))
        # The plain choices still work.
        await pick(c, node="c", arguments={"gpu": "1"})
        await wait_for(lambda: inst.lifecycle.state == "ready")
        assert farm.ran == ["choose", "start c 1"]


async def test_a_pick_whose_start_never_came_is_forgotten(make_client, farm, web):
    config = farm.config(ask_node=True)
    async with make_client(upstream(), config, web_dir=web) as (c, app):
        inst = await settled(app)
        (farm.dir / "broken").touch()
        await pick(c, node="c", arguments={"gpu": "1"})
        await wait_for(lambda: inst.lifecycle.state == "failed")
        # The same one again: refused by the backoff.
        await wait_for(lambda: not app.state.runtime.waking(inst))
        assert (await pick(c, node="c", arguments={"gpu": "1"})).status_code == 202
        await wait_for(lambda: not app.state.runtime.waking(inst))
        (farm.dir / "broken").unlink()
        farm.forget()
        await c.post(URL + "/start")
        assert farm.ran == ["choose", "start b 1"]


async def test_an_option_may_set_what_the_page_cannot(make_client, farm, web):
    """An argument without listed choices: only as the command offered it."""
    farm.answer("node=b\ngpu=7")
    config = farm.config(ask_node=True, arguments={"gpu": {"default": "0"}})
    async with make_client(upstream(), config, web_dir=web) as (c, app):
        inst = await settled(app)
        await c.get("/services/cmd/", headers=NAV)
        await offered(c)
        assert (await pick(c, node="b", arguments={"gpu": "8"})).status_code == 400
        assert (await pick(c, node="b", arguments={"gpu": "7"})).status_code == 202
        await wait_for(lambda: inst.lifecycle.state == "ready")
        assert farm.ran == ["choose", "start b 7"]


async def test_no_node_is_named_before_it_is_decided(make_client, farm, web):
    (farm.dir / "gate").touch()
    config = farm.config(ask_node=True)
    async with make_client(upstream(), config, web_dir=web) as (c, app):
        await settled(app)
        start = asyncio.create_task(c.post(URL + "/start"))
        await wait_for(lambda: farm.ran == ["choose"])
        s = await status_of(c)
        assert (s["state"], s["node"], s["chosen"]) == ("starting", None, None)
        (farm.dir / "gate").unlink()
        assert (await start).json()["ok"]


async def test_a_pick_on_the_page_of_a_pinned_service_is_the_new_pin(
    make_client, farm, web
):
    config = farm.config(ask_node=True)
    async with make_client(upstream(), config, web_dir=web) as (c, app):
        inst = await settled(app)
        await c.put(URL + "/node", json={"node": "a"})
        await pick(c, node="c", arguments={"gpu": "1"})
        await wait_for(lambda: inst.lifecycle.state == "ready")
        view = await view_of(c)
        assert view["automatic"] is False and values(view) == ("c", "1")
        assert farm.ran == ["start c 1"]


async def test_a_pin_during_the_decision_wins(make_client, farm):
    (farm.dir / "gate").touch()
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        start = asyncio.create_task(c.post(URL + "/start"))
        await wait_for(lambda: farm.ran == ["choose"])
        body = {"node": "a", "arguments": {"gpu": "0"}}  # what is in use
        assert (await c.put(URL + "/choice", json=body)).status_code == 200
        (farm.dir / "gate").unlink()
        assert (await start).json()["ok"]
        assert farm.ran == ["choose", "start a 0"]
        view = await view_of(c)
        assert view["automatic"] is False and values(view) == ("a", "0")


async def test_a_pick_overtaken_by_a_running_copy_is_not_recorded(
    make_client, farm, web
):
    config = farm.config(ask_node=True)
    async with make_client(upstream(), config, web_dir=web) as (c, app):
        inst = await settled(app)
        (farm.dir / "b.up").touch()
        await pick(c, node="a", arguments={"gpu": "0"})
        await wait_for(lambda: inst.lifecycle.state == "ready")
        assert (await view_of(c))["node"] == "b"
        ops = (await c.get(URL + "/operations")).json()
        ops = ops["operations"] if isinstance(ops, dict) else ops
        assert [o["choice"] for o in ops] == [None]


async def test_a_choice_ends_the_backoff_of_a_failed_choosing(make_client, farm):
    farm.answer("", 1)
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        await c.get("/services/cmd/")
        assert (await view_of(c))["cooldown_s"] > 0
        body = {"node": "a", "arguments": {"gpu": "0"}}  # the same as before
        r = (await c.put(URL + "/choice", json=body)).json()
        assert r["state"] == "cold" and r["cooldown_s"] == 0
        assert (await c.get("/services/cmd/")).text == "the app"


async def test_a_pin_ends_with_what_it_named(make_client, farm, tmp_path):
    async with make_client(upstream(), farm.config()) as (c, app):
        await settled(app)
        await c.put(URL + "/choice", json={"node": "c"})
    config = farm.config(nodes=["a", "b"])
    async with make_client(upstream(), config) as (c, app):
        await settled(app)
        assert (await view_of(c))["automatic"] is True
        await c.post(URL + "/start")
        assert farm.ran == ["choose", "start b 1"]
    assert "pinned" not in json.loads((tmp_path / "hestia.state.json").read_text())


async def test_the_node_is_named_once_the_last_one_is_kept(make_client, farm, web):
    farm.answer("")
    config = farm.config(ask_node=True)
    script = config["services"]["cmd"]["start"]
    script[2] += "; while [ -e hold ]; do sleep 0.02; done"
    (farm.dir / "hold").touch()
    async with make_client(upstream(), config, web_dir=web) as (c, app):
        await settled(app)
        start = asyncio.create_task(c.post(URL + "/start"))
        await wait_for(lambda: farm.ran == ["choose", "start a 0"])
        s = await status_of(c)
        assert (s["state"], s["node"], s["chosen"]) == ("starting", "a", None)
        (farm.dir / "hold").unlink()
        assert (await start).json()["ok"]
