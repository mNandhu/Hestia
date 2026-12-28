"""`logs` (D39): a service's own log, read with a command on request."""

import asyncio

import pytest

from hestia.services.registry import FIELD_TIERS, Registry, RegistryError
from hestia.services.service_logs import LOG_TAIL_BYTES, readable

from command_service import Marker, wait_for
from fake_upstream import FakeUpstream

URL = "/api/v1/services/app/logs"


def sh(script: str, *args) -> list[str]:
    return ["sh", "-c", script, "sh", *map(str, args)]


def proxied(logs: list[str] | None = None, **extra) -> dict:
    body = {"upstream": "http://app.test", **extra}
    return {"services": {"app": body | ({"logs": logs} if logs else {})}}


# --- text ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("\x1b[32mINFO\x1b[0m ready\r\n\n", "INFO ready"),
        ("\x1b]0;title\x07a\n\x1b(Bb", "a\nb"),
        (" 10%\r 50%\r100%\ndone\n", "100%\ndone"),
        ("a\tb\x00\x08c", "a\tbc"),
        ("one\n\ntwo\n", "one\n\ntwo"),
    ],
)
def test_terminal_output_becomes_plain_text(raw, shown):
    assert readable(raw, False) == shown


def test_a_line_cut_in_half_is_left_out():
    assert readable("lf a line\nnext\n", True) == "next"
    assert readable("one endless line", True) == "one endless line"


# --- definition ------------------------------------------------------------------


def test_logs_work_without_a_driver_and_may_use_env():
    s = Registry.from_dict(
        proxied(["x"], env=["TOKEN"], ssh_agent=True), environ={"TOKEN": "t"}
    ).get("app")
    assert s is not None and s.logs == ["x"]
    assert FIELD_TIERS["logs"] == "exec"
    # No new instance for it: it can change while the service is in use.
    plain = s.model_copy(update={"logs": None})
    assert plain.lifecycle_key() == s.lifecycle_key()


def test_rejects_an_empty_logs_command():
    with pytest.raises(RegistryError, match="non-empty list"):
        Registry.from_dict({"services": {"app": {"upstream": "http://a", "logs": []}}})


# --- API -------------------------------------------------------------------------


async def test_reads_the_log_with_the_granted_env(make_client, monkeypatch):
    monkeypatch.setenv("LOG_NAME", "granted")
    monkeypatch.setenv("LOG_OTHER", "not-granted")
    logs = sh('echo "$LOG_NAME ${LOG_OTHER-unset}"; echo err >&2')
    async with make_client(FakeUpstream(), proxied(logs, env=["LOG_NAME"])) as (c, _):
        assert (await c.get("/api/v1/services/app")).json()["has_logs"] is True
        r = await c.get(URL)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["output"] == "granted unset\nerr"
    assert body["truncated"] is False and body["error"] is None


async def test_reading_leaves_a_sleeping_service_asleep(make_client, tmp_path):
    m = Marker(tmp_path)
    up = FakeUpstream()
    services = {"services": {"app": m.service(logs=["echo", "old line"])}}
    async with make_client(up, services) as (c, _):
        assert (await c.get(URL)).json()["output"] == "old line"
        view = (await c.get("/api/v1/services/app")).json()
    assert view["state"] == "cold" and m.starts == 0 and up.requests == []


async def test_long_output_keeps_its_end(make_client):
    logs = sh("seq 1 60000")
    async with make_client(FakeUpstream(), proxied(logs)) as (c, _):
        body = (await c.get(URL)).json()
    lines = body["output"].split("\n")
    assert body["truncated"] is True and len(body["output"]) <= LOG_TAIL_BYTES
    assert lines[-1] == "60000"
    assert int(lines[1]) == int(lines[0]) + 1 and len(lines[0]) == 5


async def test_a_failed_command_is_reported_with_its_output(make_client):
    logs = sh("echo no such unit; exit 4")
    async with make_client(FakeUpstream(), proxied(logs)) as (c, _):
        r = await c.get(URL)
    assert r.status_code == 200 and r.json()["output"] == "no such unit"
    error = r.json()["error"]
    assert (error["kind"], error["exit_code"]) == ("command_failed", 4)


async def test_a_missing_executable_is_reported(make_client):
    async with make_client(FakeUpstream(), proxied(["no-such-tool-x"])) as (c, _):
        body = (await c.get(URL)).json()
    assert body["error"]["kind"] == "executable_not_found" and body["output"] == ""


async def test_a_command_that_follows_is_ended(make_client, tmp_path):
    ended = tmp_path / "ended"
    logs = sh("trap 'touch \"$1\"; exit' TERM; echo line; sleep 30 & wait", ended)
    async with make_client(FakeUpstream(), proxied(logs)) as (c, app):
        app.state.runtime.log_timeout_s = 0.5
        body = (await c.get(URL)).json()
    assert body["output"] == "line" and ended.exists()
    assert body["error"]["kind"] == "command_timeout"
    assert "not follow" in body["error"]["hint"]


async def test_readers_share_a_running_command(make_client, tmp_path):
    runs, gate = tmp_path / "runs", tmp_path / "gate"
    logs = sh('echo x >> "$1"; while [ ! -e "$2" ]; do sleep 0.02; done', runs, gate)
    async with make_client(FakeUpstream(), proxied(logs)) as (c, app):
        gone, *stay = [asyncio.create_task(c.get(URL)) for _ in range(3)]
        await wait_for(runs.exists)
        gone.cancel()  # a reader leaving doesn't end it for the others
        await asyncio.sleep(0.05)
        gate.touch()
        assert [(await t).json()["error"] for t in stay] == [None, None]
        assert len(runs.read_text().splitlines()) == 1
        await c.get(URL)
        assert len(runs.read_text().splitlines()) == 2
        assert app.state.runtime._log_reads == {}


async def test_shutdown_ends_a_running_read(make_client, tmp_path):
    ended = tmp_path / "ended"
    started = tmp_path / "started"
    logs = sh(
        'trap \'touch "$1"; exit\' TERM; touch "$2"; sleep 30 & wait', ended, started
    )
    async with make_client(FakeUpstream(), proxied(logs)) as (c, _):
        read = asyncio.create_task(c.get(URL))
        await wait_for(started.exists)
    await wait_for(ended.exists)
    read.cancel()
    await asyncio.gather(read, return_exceptions=True)


async def test_without_a_logs_command(make_client):
    async with make_client(FakeUpstream(), proxied()) as (c, _):
        assert (await c.get("/api/v1/services/app")).json()["has_logs"] is False
        r = await c.get(URL)
        assert r.status_code == 404 and r.json()["kind"] == "no_logs"
        r = await c.get("/api/v1/services/nope/logs")
        assert r.status_code == 404 and r.json()["kind"] == "unknown_service"


async def test_needs_the_api_key(make_client):
    async with make_client(FakeUpstream(), proxied(["echo", "secret"])) as (c, _):
        r = await c.get(URL, headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401 and "secret" not in r.text
