"""Tunnels, pinned upstream CAs and the Origin rewrite (D30)."""

import asyncio
import contextlib
import shutil
import socket
import ssl
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from starlette.requests import Request

from hestia.services import upstream_tunnel
from hestia.services.proxy_stream import _request_headers
from hestia.services.registry import Registry, RegistryError, Service
from hestia.services.service_instance import build_upstream
from hestia.services.upstream_tunnel import Tunnel

from fake_upstream import FakeUpstream

# Stands in for `ssh -N -L`: listens on the port it's given until killed.
LISTENER = """
import socket, sys, time
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", int(sys.argv[1])))
s.listen()
while True:
    s.accept()[0].close()
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def accepts(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
    except OSError:
        return False
    return True


def listener_argv(port: int) -> list[str]:
    return [sys.executable, "-c", LISTENER, str(port)]


@pytest.fixture(autouse=True)
def quick_backoff(monkeypatch):
    monkeypatch.setattr(upstream_tunnel, "_BACKOFF_MIN_S", 0.05)
    monkeypatch.setattr(upstream_tunnel, "_POLL_S", 0.02)


def tunnel(argv: list[str], port: int, tmp_path: Path) -> Tunnel:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    return Tunnel("t", argv, env=env, cwd=tmp_path, host="127.0.0.1", port=port)


# --- the registry ---------------------------------------------------------------


def svc(**fields) -> dict:
    return {"services": {"a": {"upstream": "http://127.0.0.1:17000", **fields}}}


@pytest.mark.parametrize(
    "fields, match",
    [
        ({"tunnel": []}, "non-empty list"),
        (
            {"upstream": "http://gpu-box:7000", "tunnel": ["ssh"]},
            "local end",
        ),
        (
            {
                "tunnel": ["ssh"],
                "driver": "command",
                "start": ["a"],
                "stop": ["b"],
                "health_path": None,
            },
            "readiness 'tcp'",
        ),
        ({"tls_ca": "not a certificate"}, "PEM"),
        ({"ssh_agent": True}, "only apply with a driver"),
    ],
)
def test_rejects(fields, match):
    with pytest.raises(RegistryError, match=match):
        Registry.from_dict(svc(**fields))


def test_tls_ca_needs_https(cert):
    with pytest.raises(RegistryError, match="https upstream"):
        Registry.from_dict(svc(tls_ca=cert.pem))


@pytest.mark.parametrize("host", ["localhost", "127.0.0.2", "[::1]"])
def test_a_tunnel_on_a_none_service_may_use_the_agent(host):
    s = Registry.from_dict(
        svc(upstream=f"http://{host}:17000", tunnel=["ssh", "-N"], ssh_agent=True)
    ).get("a")
    assert s.tunnel == ["ssh", "-N"] and s.ssh_agent


def test_tunnel_and_ca_are_lifecycle_fields(cert):
    base = Service(id="a", upstream="https://localhost:1")
    assert (
        Service(id="a", upstream="https://localhost:1", tunnel=["x"]).lifecycle_key()
        != base.lifecycle_key()
    )
    assert (
        Service(id="a", upstream="https://localhost:1", tls_ca=cert.pem).lifecycle_key()
        != base.lifecycle_key()
    )


# --- the tunnel -----------------------------------------------------------------


async def test_up_once_its_port_accepts_and_gone_when_cancelled(tmp_path):
    port = free_port()
    t = tunnel(listener_argv(port), port, tmp_path)
    task = asyncio.ensure_future(t.run())
    try:
        assert await t.wait_up(10)
        assert t.up and t.last_error is None
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert not t.up
    assert not accepts(port)  # the process group was ended


async def test_restarted_after_it_exits(tmp_path):
    port = free_port()
    marker = tmp_path / "ran"
    # Exits with a message the first time, listens the second.
    script = (
        "import pathlib, sys\n"
        f"m = pathlib.Path({str(marker)!r})\n"
        "if not m.exists():\n"
        "    m.touch(); print('bind failed', file=sys.stderr); sys.exit(255)\n"
        + LISTENER
    )
    t = tunnel([sys.executable, "-c", script, str(port)], port, tmp_path)
    task = asyncio.ensure_future(t.run())
    try:
        assert await t.wait_up(10)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_reports_why_it_ended(tmp_path):
    t = tunnel(
        [
            sys.executable,
            "-c",
            "import sys; print('no route', file=sys.stderr); sys.exit(3)",
        ],
        free_port(),
        tmp_path,
    )
    task = asyncio.ensure_future(t.run())
    try:
        for _ in range(200):
            if t.last_error:
                break
            await asyncio.sleep(0.01)
        assert t.last_error == "exit 3"
        assert not await t.wait_up(0.05)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_a_cancel_while_it_ends_on_its_own_is_never_lost(tmp_path):
    # It exits by itself while a grandchild keeps stderr open, so ending the
    # run waits on the reader: a cancel arriving then must end the task, not
    # start the command again.
    runs = tmp_path / "runs"
    script = (
        f"import subprocess, sys; open({str(runs)!r}, 'a').write('x');"
        "subprocess.Popen(['sleep', '5']); sys.exit(1)"
    )
    t = tunnel([sys.executable, "-c", script], free_port(), tmp_path)
    task = asyncio.ensure_future(t.run())
    for _ in range(300):
        if runs.exists():
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.15)  # it has exited; the run is ending
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert task.cancelled()
    count = runs.read_text()
    await asyncio.sleep(0.3)
    assert runs.read_text() == count  # never started again


async def test_missing_executable(tmp_path):
    t = tunnel(["no-such-tunnel-cmd"], free_port(), tmp_path)
    task = asyncio.ensure_future(t.run())
    try:
        for _ in range(200):
            if t.last_error:
                break
            await asyncio.sleep(0.01)
        assert "not found" in (t.last_error or "")
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_the_runtime_runs_a_services_tunnel_while_it_is_configured(
    make_client, tmp_path
):
    port = free_port()
    services = {
        "services": {
            "t": {
                "upstream": f"http://127.0.0.1:{port}",
                "tunnel": listener_argv(port),
            }
        }
    }
    async with make_client(FakeUpstream(), services) as (_c, app):
        rt = app.state.runtime
        inst = rt.instance("t")
        assert inst.problems == ()
        assert await inst.upstream.tunnel.wait_up(10)
        # Removed (and idle): its tunnel ends.
        rt.instance_set.reconfigure(Registry.from_dict({"services": {}}), lambda: None)
        for _ in range(300):
            if not accepts(port):
                break
            await asyncio.sleep(0.02)
        assert not accepts(port)
        # Back again: a new tunnel.
        rt.instance_set.reconfigure(Registry.from_dict(services), lambda: None)
        assert await rt.instance("t").upstream.tunnel.wait_up(10)
    assert not accepts(port)  # shutdown ends it too


async def test_a_missing_tunnel_command_is_a_problem(make_client):
    services = {
        "services": {
            "t": {"upstream": "http://127.0.0.1:1", "tunnel": ["no-such-tunnel-cmd"]}
        }
    }
    async with make_client(FakeUpstream(), services) as (_c, app):
        (p,) = app.state.runtime.instance("t").problems
        assert (p.kind, p.purpose) == ("executable_not_found", "tunnel")


# --- pinned CA ------------------------------------------------------------------


class Cert:
    def __init__(self, key: Path, pem: str):
        self.key = key
        self.pem = pem


def make_cert(tmp: Path, name: str) -> Cert:
    key, crt = tmp / f"{name}.key", tmp / f"{name}.pem"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
            "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
            "-keyout", str(key), "-out", str(crt),
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    return Cert(key, crt.read_text())


@pytest.fixture(scope="session")
def cert(tmp_path_factory):
    if shutil.which("openssl") is None:
        pytest.skip("needs the openssl CLI")
    return make_cert(tmp_path_factory.mktemp("certs"), "upstream")


@contextlib.asynccontextmanager
async def tls_server(cert: Cert, tmp_path: Path):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    crt = tmp_path / "server.pem"
    crt.write_text(cert.pem)
    ctx.load_cert_chain(crt, cert.key)

    async def answer(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=ctx)
    async with server:
        yield server.sockets[0].getsockname()[1]


async def test_a_pinned_ca_is_trusted_and_only_it(cert, tmp_path):
    other = make_cert(tmp_path, "other")
    async with tls_server(cert, tmp_path) as port, httpx.AsyncClient() as shared:
        url = f"https://localhost:{port}"
        pinned = build_upstream(
            Service(id="a", upstream=url, tls_ca=cert.pem),
            shared,
            cwd=tmp_path,
            environ={},
        )
        wrong = build_upstream(
            Service(id="a", upstream=url, tls_ca=other.pem),
            shared,
            cwd=tmp_path,
            environ={},
        )
        assert pinned.owns_client and pinned.tls_context is not None
        try:
            assert not wrong.client.is_closed
            r = await pinned.client.get(url + "/")
            assert (r.status_code, r.text) == (200, "ok")
            with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
                await wrong.client.get(url + "/")
        finally:
            await pinned.aclose()
            await wrong.aclose()


async def test_no_ca_shares_the_runtime_client(tmp_path):
    async with httpx.AsyncClient() as shared:
        up = build_upstream(
            Service(id="a", upstream="http://h:1"), shared, cwd=tmp_path, environ={}
        )
        assert up.client is shared and not up.owns_client and up.tunnel is None


# --- Origin rewrite ---------------------------------------------------------------


def origin_after(origin: str, *, rewrite: bool = True, host: str = "hestia:8080"):
    service = Service(
        id="c", upstream="https://localhost:17670/", rewrite_origin=rewrite
    )
    scope = {
        "type": "http",
        "method": "POST",
        "scheme": "http",
        "path": "/services/c/prompt",
        "query_string": b"",
        "headers": [(b"host", host.encode()), (b"origin", origin.encode())],
        "client": ("100.1.2.3", 5000),
        "server": ("hestia", 8080),
    }
    headers = dict(_request_headers(Request(scope), service))
    return headers[b"origin"].decode()


def test_rewrites_only_hestias_own_origin():
    assert origin_after("http://hestia:8080") == "https://localhost:17670"
    assert origin_after("HTTP://Hestia:8080") == "https://localhost:17670"
    assert origin_after("https://evil.example") == "https://evil.example"
    assert origin_after("null") == "null"
    assert origin_after("http://hestia:8081") == "http://hestia:8081"


def test_default_ports_match():
    assert origin_after("http://hestia", host="hestia:80") == "https://localhost:17670"


def test_off_by_default():
    assert origin_after("http://hestia:8080", rewrite=False) == "http://hestia:8080"


async def test_boot_reconciliation_looks_once_the_tunnel_is_up():
    # A running service seen through a tunnel that isn't up yet would be
    # adopted as "up but not ready" (failed).
    from types import SimpleNamespace

    from hestia.services.lifecycle_tasks import TUNNEL_WAIT_S, reconcile_at_boot

    order = []

    async def ready(timeout_s):
        assert timeout_s == TUNNEL_WAIT_S
        await asyncio.sleep(0.01)
        order.append("tunnel up")

    async def reconcile():
        order.append("look")
        return None

    inst = SimpleNamespace(
        service=SimpleNamespace(id="t", readiness_mode="http", status=None),
        upstream=SimpleNamespace(ready=ready),
        lifecycle=SimpleNamespace(reconcile=reconcile),
    )
    await reconcile_at_boot(inst)
    assert order == ["tunnel up", "look"]


async def test_reports_changes_only_and_never_the_commands_output(tmp_path):
    seen = []
    argv = ["sh", "-c", "echo secret >&2; exit 3"]
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    t = Tunnel(
        "t",
        argv,
        env=env,
        cwd=tmp_path,
        host="127.0.0.1",
        port=free_port(),
        on_change=lambda: seen.append((t.up, t.last_error)),
    )
    task = asyncio.create_task(t.run())
    await asyncio.sleep(0.5)  # several runs, all failing the same way
    task.cancel()
    await asyncio.wait([task])
    assert seen == [(False, "exit 3")]


async def test_the_service_view_shows_the_tunnel(make_client, tmp_path):
    port = free_port()
    services = {
        "services": {
            "a": {
                "upstream": f"http://127.0.0.1:{port}",
                "tunnel": listener_argv(port),
            },
            "b": {"upstream": "http://b.test"},
        }
    }
    async with make_client(FakeUpstream(lambda r: httpx.Response(200)), services) as (
        c,
        app,
    ):
        with app.state.runtime.events.subscribe() as sub:
            async with asyncio.timeout(10):
                while (await anext(sub)).service_id != "a":
                    pass
            view = (await c.get("/api/v1/services/a")).json()["tunnel"]
            assert view["up"] is True and view["last_error"] is None
            assert (await c.get("/api/v1/services/b")).json()["tunnel"] is None
