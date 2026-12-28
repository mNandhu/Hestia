"""The docker, process and http drivers (D36, D37) and wake-on-LAN (D38)."""

import asyncio
import json
import os
import socket
import sys
import time

import httpx
import pytest

from hestia.services.command_runner import CommandRunner
from hestia.services.driver_base import Observation, OperationError
from hestia.services.driver_command import CommandDriver
from hestia.services.driver_docker import DockerDriver, docker_client
from hestia.services.driver_http import HttpDriver
from hestia.services.driver_process import ProcessDriver, ProcessTable
from hestia.services.driver_waking import WakingDriver, magic_packet
from hestia.services.health_check import ServiceHealth
from hestia.services.registry import Registry, RegistryError, Service

from command_service import wait_for
from config_app import file_client, jdelete, jpost, services_yaml, settle_boot
from fake_lifecycle import FakeDriver

UP = {"upstream": "http://svc.test"}
DOCKER = {**UP, "driver": "docker", "container": "web"}
HTTP = {
    **UP,
    "driver": "http",
    "start_request": {"url": "http://api.test/on"},
    "stop_request": {"url": "http://api.test/off"},
}
WOL = {"mac": "00:11:22:33:44:55", "wait_for": "box:22"}
SSH = {**UP, "driver": "command", "start": ["true"], "stop": ["true"]}


def service(**fields) -> Service:
    return Service.model_validate({"id": "svc", **fields})


def commands(s: Service, tmp_path, environ=None) -> CommandDriver:
    return CommandDriver(
        lambda: s, CommandRunner(2), cwd=tmp_path, environ=environ or {}
    )


def soon(s: float = 5.0) -> float:
    return time.monotonic() + s


# --- the registry ----------------------------------------------------------------


@pytest.mark.parametrize(
    "fields, match",
    [
        ({**UP, "container": "web"}, "container only apply with a driver"),
        ({**UP, "driver": "docker"}, "'docker' needs container"),
        ({**DOCKER, "container": "a/b"}, "container name"),
        ({**DOCKER, "start": ["x"]}, "start only applies with driver 'command'"),
        ({**DOCKER, "docker_host": "http://x:1"}, "unix:///path"),
        ({**DOCKER, "docker_host": "tcp://x"}, "unix:///path"),
        ({**UP, "driver": "process"}, "'process' needs run"),
        ({**UP, "driver": "process", "run": ["x"], "wake_on_lan": WOL}, "wake_on_lan"),
        ({**UP, "driver": "http"}, "needs start_request and stop_request"),
        ({**HTTP, "start_request": {"url": "ftp://x"}}, "http or https URL"),
        ({**HTTP, "start_request": {"url": "http://u:p@x"}}, "credentials"),
        (
            {**HTTP, "stop_request": {"url": "http://x/${TOKEN}"}},
            "not listed in env",
        ),
        ({**SSH, "wake_on_lan": {"mac": "nope"}}, "MAC address"),
        ({**SSH, "wake_on_lan": {"mac": WOL["mac"]}}, "needs wait_for"),
        ({**SSH, "wake_on_lan": {**WOL, "wait_for": "box"}}, "host:port"),
        ({**UP, "driver": "command", "stop": ["x"]}, "needs start"),
    ],
)
def test_the_registry_checks_driver_fields(fields, match):
    with pytest.raises(RegistryError, match=match) as e:
        Registry.from_dict({"services": {"a": fields}})
    assert "u:p" not in str(e.value)


def test_a_machine_alone_needs_no_start_command():
    s = service(
        **UP, driver="command", stop=["x"], wake_on_lan={"mac": "00-11-22-33-44-55"}
    )
    assert s.start is None


def test_a_field_at_its_default_is_no_stray():
    s = service(**DOCKER)
    assert Service.model_validate(s.model_dump()) == s


# --- docker ----------------------------------------------------------------------


class Engine:
    """The container endpoints of a Docker Engine."""

    def __init__(self, state="exited", status=None, error=None):
        self.state, self.status, self.error = state, status, error
        self.calls: list[str] = []

    def __call__(self, r: httpx.Request) -> httpx.Response:
        self.calls.append(f"{r.method} {r.url.raw_path.decode()}")
        if self.error is not None:
            raise self.error
        if self.status is not None:
            return httpx.Response(self.status, json={"message": "secret reason"})
        if r.url.path.endswith("/json"):
            return httpx.Response(200, json={"State": {"Status": self.state}})
        was, self.state = (
            self.state,
            "running" if r.url.path.endswith("/start") else "exited",
        )
        return httpx.Response(304 if was == self.state else 204)

    def driver(self, tmp_path) -> DockerDriver:
        s = service(**DOCKER)
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(self), base_url="http://docker"
        )
        return DockerDriver(lambda: s, commands(s, tmp_path), client)


async def test_docker_starts_stops_and_reads_the_state(tmp_path):
    engine = Engine()
    d = engine.driver(tmp_path)
    assert (await d.status()).state is Observation.STOPPED
    for _ in range(2):  # the second time it's already so (304)
        await d.start(soon())
        assert (await d.status()).state is Observation.RUNNING
    for _ in range(2):
        await d.stop()
        assert (await d.status()).state is Observation.STOPPED
    assert engine.calls[1] == "POST /containers/web/start"
    assert "POST /containers/web/stop" in engine.calls


@pytest.mark.parametrize(
    "state, seen",
    [
        ("created", Observation.STOPPED),
        ("dead", Observation.STOPPED),
        ("paused", Observation.RUNNING),
        ("restarting", Observation.RUNNING),
        ("removing", Observation.UNKNOWN),
    ],
)
async def test_docker_states(tmp_path, state, seen):
    assert (await Engine(state).driver(tmp_path).status()).state is seen


async def test_docker_errors(tmp_path, caplog):
    missing = Engine(status=404).driver(tmp_path)
    assert (await missing.status()).state is Observation.STOPPED
    with pytest.raises(OperationError) as e:
        await missing.start(soon())
    assert e.value.kind == "container_not_found"

    failing = Engine(status=500).driver(tmp_path)
    assert (await failing.status()).state is Observation.UNKNOWN
    with pytest.raises(OperationError) as e:
        await failing.start(soon())
    # Docker's reason goes to the log only.
    assert e.value.kind == "request_failed" and "secret" not in str(e.value)
    assert "secret reason" in caplog.text

    down = Engine(error=httpx.ConnectError("refused")).driver(tmp_path)
    assert (await down.status()).state is Observation.UNKNOWN
    with pytest.raises(OperationError) as e:
        await down.start(soon())
    assert e.value.spawned is False


async def test_docker_over_a_unix_socket(tmp_path):
    path = tmp_path / "docker.sock"
    seen = []

    async def answer(reader, writer):
        seen.append((await reader.readuntil(b"\r\n\r\n")).split(b"\r\n")[0])
        writer.write(b"HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n")
        writer.close()

    async with await asyncio.start_unix_server(answer, path):
        s = service(**DOCKER, docker_host=f"unix://{path}")
        d = DockerDriver(lambda: s, commands(s, tmp_path))
        await d.start(soon())
        await d.aclose()
    assert seen == [b"POST /containers/web/start HTTP/1.1"]


async def test_docker_over_tcp():
    client = docker_client("tcp://10.0.0.5:2375")
    assert str(client.base_url) == "http://10.0.0.5:2375"
    await client.aclose()


# --- http ------------------------------------------------------------------------


def http_driver(tmp_path, answer, environ=None, **fields) -> HttpDriver:
    s = service(**{**HTTP, **fields})
    env = environ or {}
    return HttpDriver(
        lambda: s,
        commands(s, tmp_path, env),
        environ=env,
        transport=httpx.MockTransport(answer),
    )


async def test_http_sends_the_configured_requests(tmp_path):
    seen = []

    def answer(r):
        seen.append((r.method, str(r.url), r.headers.get("authorization"), r.content))
        return httpx.Response(202)

    d = http_driver(
        tmp_path,
        answer,
        {"TOKEN": "s3cret", "HOOK": "h00k"},
        env=["TOKEN", "HOOK"],
        start_request={
            "url": "http://api.test/hook/${HOOK}",
            "method": "PUT",
            "headers": {"Authorization": "Bearer ${TOKEN}"},
            "body": json.dumps({"on": True}),
        },
    )
    await d.start(soon())
    await d.stop()
    assert await d.status() is None  # no status command
    assert seen == [
        ("PUT", "http://api.test/hook/h00k", "Bearer s3cret", b'{"on": true}'),
        ("POST", "http://api.test/off", None, b""),
    ]


@pytest.mark.parametrize(
    "answer, kind, spawned",
    [
        (lambda r: httpx.Response(500, text="secret"), "request_failed", None),
        (
            lambda r: httpx.Response(302, headers={"location": "/x"}),
            "request_failed",
            None,
        ),
        (httpx.ConnectError("no secret"), "request_failed", False),
        (httpx.ReadTimeout("secret"), "request_timeout", None),
        (httpx.RemoteProtocolError("secret"), "request_failed", None),
    ],
)
async def test_http_failures_tell_nothing_secret(tmp_path, answer, kind, spawned):
    def respond(r):
        if isinstance(answer, Exception):
            raise answer
        return answer(r)

    d = http_driver(tmp_path, respond)
    with pytest.raises(OperationError) as e:
        await d.start(soon())
    assert (e.value.kind, e.value.spawned) == (kind, spawned)
    assert "secret" not in str(e.value) and "api.test" not in str(e.value)


async def test_http_stops_waiting_at_the_deadline(tmp_path):
    async def slow(r):
        await asyncio.sleep(30)

    d = http_driver(tmp_path, slow)
    started = time.monotonic()
    with pytest.raises(OperationError) as e:
        await d.start(soon(0.1))
    assert e.value.kind == "request_timeout" and time.monotonic() - started < 2


# --- process ---------------------------------------------------------------------

# Serves 200 on the given port and records its pid; ends itself on GET /die.
SERVER = """
import http.server, os, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Length", "2")
        self.end_headers(); self.wfile.write(b"ok"); self.wfile.flush()
        if self.path == "/die": os._exit(7)
print("listening", flush=True)
open(sys.argv[2], "a").write(f"{os.getpid()}\\n")
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def process_driver(tmp_path, run, exits=None, table=None, **fields) -> ProcessDriver:
    s = service(**UP, driver="process", run=run, **fields)
    return ProcessDriver(
        lambda: s,
        commands(s, tmp_path),
        table or ProcessTable(),
        cwd=tmp_path,
        environ={"PATH": os.environ["PATH"]},
        on_exit=(exits if exits is not None else []).append,
    )


async def test_a_process_runs_until_stopped_with_all_it_started(tmp_path):
    exits = []
    pids = tmp_path / "pids"
    d = process_driver(
        tmp_path,
        ["sh", "-c", f"echo $$ > {pids}; sleep 60 & echo $! >> {pids}; wait"],
        exits,
    )
    assert (await d.status()).state is Observation.STOPPED
    await d.start(soon())
    await d.start(soon())  # already up: no second one
    await wait_for(lambda: pids.exists() and len(pids.read_text().split()) == 2)
    assert (await d.status()).state is Observation.RUNNING and d.exited() is None
    await d.stop()
    assert (await d.status()).state is Observation.STOPPED
    assert not any(alive(int(p)) for p in pids.read_text().split())
    assert exits == [] and d.exited() is None


async def test_a_process_that_ignores_sigterm_is_killed(tmp_path):
    ready = tmp_path / "ready"
    d = process_driver(
        tmp_path,
        ["sh", "-c", f"trap '' TERM; touch {ready}; while :; do sleep 0.05; done"],
        stop_confirm_s=0.2,
    )
    await d.start(soon())
    await wait_for(ready.exists)
    await asyncio.wait_for(d.stop(), 3)
    assert (await d.status()).state is Observation.STOPPED


async def test_a_process_that_ends_by_itself_is_reported(tmp_path, caplog):
    exits = []
    d = process_driver(tmp_path, ["sh", "-c", "echo out of memory; exit 3"], exits)
    await d.start(soon())
    await wait_for(lambda: exits)
    assert d.exited() is exits[0]
    assert (exits[0].kind, exits[0].exit_code) == ("process_exited", 3)
    assert "out of memory" in caplog.text and "memory" not in str(exits[0])


async def test_a_missing_program_and_its_config_problem(tmp_path):
    d = process_driver(tmp_path, ["no-such-program"])
    with pytest.raises(OperationError) as e:
        await d.start(soon())
    assert e.value.kind == "executable_not_found"
    assert [p for p, _ in d._commands.missing_executables()] == ["run"]


async def test_a_replaced_instances_process_is_gone_before_the_next_starts(tmp_path):
    table = ProcessTable()
    ready = tmp_path / "ready"
    slow = f"trap 'sleep 0.3; rm {ready}; exit' TERM; touch {ready}; while :; do sleep 0.05; done"
    old = process_driver(tmp_path, ["sh", "-c", slow], table=table)
    await old.start(soon())
    await wait_for(ready.exists)
    closing = asyncio.create_task(old.aclose())
    await asyncio.sleep(0)
    new = process_driver(tmp_path, ["sleep", "60"], table=table)
    await new.start(soon())
    assert not ready.exists()
    await closing
    await new.aclose()


def process_yaml(tmp_path, port: int) -> str:
    return services_yaml(
        {
            "p": {
                "upstream": f"http://127.0.0.1:{port}",
                "driver": "process",
                "run": [
                    sys.executable,
                    "-c",
                    SERVER,
                    str(port),
                    str(tmp_path / "pids"),
                ],
                "start_timeout_s": 10,
            },
            "plain": UP,
        }
    )


def real() -> httpx.AsyncHTTPTransport:
    """The proxy's own transport, not the fake upstream."""
    return httpx.AsyncHTTPTransport()


async def test_another_server_on_the_port_is_not_the_process(tmp_path):
    # The fake upstream answers the health path all the time.
    async with file_client(tmp_path, process_yaml(tmp_path, free_port())) as (_c, app):
        await settle_boot(app)
        assert app.state.runtime.instance("p").lifecycle.state == "cold"


async def test_a_process_service_through_the_app(tmp_path):
    pids = tmp_path / "pids"

    def current() -> int:
        return int(pids.read_text().split()[-1])

    async with file_client(tmp_path, process_yaml(tmp_path, free_port()), real()) as (
        c,
        app,
    ):
        await settle_boot(app)
        lc = app.state.runtime.instance("p").lifecycle
        assert lc.state == "cold"
        assert (await jpost(c, "/api/v1/services/p/start")).json()["ok"]
        first = current()
        # Ends by itself: seen at once, and the next start works.
        async with httpx.AsyncClient() as direct:
            await direct.get(
                app.state.runtime.instance("p").service.upstream_base + "/die"
            )
        await wait_for(lambda: lc.state == "cold")
        view = (await c.get("/api/v1/services/p")).json()
        assert view["last_error"]["kind"] == "process_exited"
        assert (await jpost(c, "/api/v1/services/p/start")).json()["ok"]
        assert current() != first and alive(current())
        # Removing the service ends its process.
        config = (await c.get("/api/v1/config")).json()
        r = await jdelete(c, "/api/v1/config/services/p", config["revision"])
        assert r.status_code == 200, r.text
        await wait_for(lambda: not alive(current()))


async def test_shutdown_ends_the_process(tmp_path):
    async with file_client(tmp_path, process_yaml(tmp_path, free_port()), real()) as (
        c,
        app,
    ):
        await settle_boot(app)
        assert (await jpost(c, "/api/v1/services/p/start")).json()["ok"]
        pid = int((tmp_path / "pids").read_text())
        assert alive(pid)
    assert not alive(pid)


async def test_a_process_that_ends_during_its_start_fails_the_start_at_once(tmp_path):
    text = services_yaml(
        {
            "p": {
                "upstream": f"http://127.0.0.1:{free_port()}",
                "driver": "process",
                "run": ["sh", "-c", "exit 4"],
                "start_timeout_s": 30,
            }
        }
    )
    async with file_client(tmp_path, text, real()) as (c, app):
        await settle_boot(app)
        r = await asyncio.wait_for(jpost(c, "/api/v1/services/p/start"), 5)
        error = r.json()["error"]
        assert (error["kind"], error["exit_code"]) == ("process_exited", 4)
        assert r.json()["service"]["state"] == "failed"


# --- wake-on-LAN -----------------------------------------------------------------


def test_magic_packet():
    packet = magic_packet("00:11:22:aa:BB:cc")
    assert packet == b"\xff" * 6 + bytes.fromhex("001122aabbcc") * 16


async def test_waking_waits_for_the_machine_then_starts(monkeypatch):
    port = free_port()
    s = service(**SSH, wake_on_lan={**WOL, "wait_for": f"127.0.0.1:{port}"})
    monkeypatch.setattr("hestia.services.driver_waking._RESEND_S", 0.05)
    sent, servers = [], []
    inner = FakeDriver()

    def send(wol):
        sent.append(wol.mac)
        assert inner.start_calls == 0
        if len(sent) == 3:  # it takes a while to come up
            listener = socket.create_server(("127.0.0.1", port))
            servers.append(listener)

    d = WakingDriver(lambda: s, inner, send)
    await d.start(soon())
    assert len(sent) == 3 and inner.start_calls == 1
    await d.start(soon())  # awake already: no packet
    assert len(sent) == 3 and inner.start_calls == 2
    servers[0].close()


async def test_a_machine_that_stays_asleep_fails_the_start():
    s = service(**SSH, wake_on_lan={**WOL, "wait_for": f"127.0.0.1:{free_port()}"})
    inner = FakeDriver()
    with pytest.raises(OperationError) as e:
        await WakingDriver(lambda: s, inner, lambda wol: None).start(soon(0.2))
    assert e.value.kind == "machine_unreachable" and inner.start_calls == 0


async def test_a_packet_that_cant_be_sent_is_an_error():
    s = service(**UP, driver="command", stop=["x"], wake_on_lan={"mac": WOL["mac"]})

    def send(wol):
        raise OSError(101, "Network is unreachable")

    with pytest.raises(OperationError) as e:
        await WakingDriver(lambda: s, FakeDriver(), send).start(soon())
    assert "Network is unreachable" in str(e.value)


@pytest.mark.parametrize("waking", [True, False])
async def test_no_answer_means_stopped_only_for_a_machine_hestia_wakes(
    monkeypatch, waking
):
    async def hang(host, port):
        await asyncio.sleep(30)

    monkeypatch.setattr("hestia.services.health_check._connect_any", hang)
    s = service(**SSH, **({"wake_on_lan": WOL} if waking else {}))
    async with httpx.AsyncClient() as client:
        health = ServiceHealth(lambda: s, client, FakeDriver(), probe_timeout_s=0.05)
        seen = await health.observe()
    assert seen.state is (Observation.STOPPED if waking else Observation.UNKNOWN)
