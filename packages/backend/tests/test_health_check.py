"""ServiceHealth and probe() against real sockets (D11, D18, D22)."""

import asyncio
import contextlib
import socket
import time

import httpx
import pytest

from hestia.services.driver_base import (
    NoneDriver,
    Observation,
    ObserveResult,
    ReadyResult,
)
from hestia.services.health_check import ServiceHealth
from hestia.services.health_probe import probe
from hestia.services.registry import Service

RUNNING, STOPPED, UNKNOWN = (
    Observation.RUNNING,
    Observation.STOPPED,
    Observation.UNKNOWN,
)


def free_port() -> int:
    """A port nothing listens on (bound, then released)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def svc(port: int | None = None, host: str = "127.0.0.1", **kw) -> Service:
    port_part = f":{port}" if port else ""
    return Service.model_validate(
        {"id": "t", "upstream": f"http://{host}{port_part}", **kw}
    )


class FakeDriver:
    manages_lifecycle = True

    def __init__(self, result: ObserveResult | None = None):
        self.result = result
        self.calls = 0

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def status(self) -> ObserveResult | None:
        self.calls += 1
        return self.result


@pytest.fixture
async def client():
    async with httpx.AsyncClient(trust_env=False) as c:
        yield c


def health(service, client, driver=None, **kw) -> ServiceHealth:
    kw.setdefault("poll_interval_s", 0.02)
    kw.setdefault("probe_timeout_s", 0.5)
    return ServiceHealth(service, client, driver or NoneDriver(), **kw)


@contextlib.asynccontextmanager
async def http_server(status: int = 200, *, hang: bool = False, port: int = 0):
    """A real HTTP/1.1 server answering every request with `status` (or never)."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            await reader.readuntil(b"\r\n\r\n")
            if hang:
                await reader.read()  # until the client gives up and closes
            writer.write(
                f"HTTP/1.1 {status} X\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode()
            )
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", port)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        await server.wait_closed()


@contextlib.asynccontextmanager
async def tcp_listener(port: int = 0):
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", port)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        await server.wait_closed()


# --- observation: HTTP ---


async def test_http_200_is_running(client):
    async with http_server(200) as port:
        o = await health(svc(port), client).observe()
    assert o.state is RUNNING and o.source == "http"
    assert o.status_code == 200 and o.latency_ms is not None


async def test_http_503_is_unknown(client):
    async with http_server(503) as port:
        o = await health(svc(port), client).observe()
    assert o.state is UNKNOWN and o.detail == "HTTP 503" and o.status_code == 503


async def test_http_404_ok_when_listed(client):
    async with http_server(404) as port:
        s = svc(port, health_ok_status=[200, 404])
        assert (await health(s, client).observe()).state is RUNNING
        # …and a plain 2xx is *not* healthy once an explicit list excludes it.
    async with http_server(200) as port:
        s = svc(port, health_ok_status=[404])
        assert (await health(s, client).observe()).state is UNKNOWN


async def test_http_refused_is_stopped(client):
    o = await health(svc(free_port()), client).observe()
    assert o.state is STOPPED and o.source == "http"
    assert o.detail == "connection refused"


async def test_http_refused_on_localhost_both_families(client):
    # `localhost` resolves to ::1 and 127.0.0.1; both refused must still be STOPPED.
    o = await health(svc(free_port(), host="localhost"), client).observe()
    assert o.state is STOPPED


async def test_dns_failure_is_unknown(client):
    o = await health(svc(host="nonexistent.invalid"), client).observe()
    assert o.state is UNKNOWN and o.source == "http"


async def test_http_timeout_is_unknown(client):
    async with http_server(hang=True) as port:
        t0 = time.monotonic()
        o = await health(svc(port), client, probe_timeout_s=0.15).observe()
    assert o.state is UNKNOWN and o.detail == "timeout"
    assert time.monotonic() - t0 < 1


# --- observation: TCP ---


async def test_tcp_listener_is_running(client):
    async with tcp_listener() as port:
        o = await health(svc(port, health_path=None), client).observe()
    assert o.state is RUNNING and o.source == "tcp"


async def test_tcp_refused_is_stopped(client):
    o = await health(svc(free_port(), health_path=None), client).observe()
    assert o.state is STOPPED and o.source == "tcp"


async def test_tcp_refused_on_localhost_both_families(client):
    s = svc(free_port(), host="localhost", health_path=None)
    assert (await health(s, client).observe()).state is STOPPED


async def test_tcp_dns_failure_is_unknown(client):
    s = svc(host="nonexistent.invalid", health_path=None)
    o = await health(s, client, probe_timeout_s=2).observe()
    assert o.state is UNKNOWN and o.source == "tcp"


async def test_tcp_default_port_from_scheme(client):
    s = Service.model_validate(
        {"id": "t", "upstream": "http://127.0.0.1", "health_path": None}
    )
    # Port 80 on loopback: either nothing listens (STOPPED) or something does;
    # what matters is that it is a definite answer, not an exception.
    assert (await health(s, client).observe()).state in (RUNNING, STOPPED)


async def test_observe_never_raises_on_closed_client():
    c = httpx.AsyncClient(trust_env=False)
    await c.aclose()
    o = await health(svc(free_port()), c).observe()
    assert o.state is UNKNOWN and o.source == "http"


# --- status precedence ---


async def test_status_overrides_endpoint(client):
    # The endpoint is refused (STOPPED) but `status` says RUNNING: status wins.
    fake = ObserveResult(RUNNING, "status", "exit 0", exit_code=0)
    d = FakeDriver(fake)
    o = await health(svc(free_port()), client, d).observe()
    assert o is fake and d.calls == 1


async def test_status_none_falls_back_to_endpoint(client):
    async with http_server(200) as port:
        o = await health(svc(port), client, FakeDriver(None)).observe()
    assert o.state is RUNNING and o.source == "http"


# --- wait_ready ---


async def test_wait_ready_when_listener_starts_midway(client):
    port = free_port()
    s = svc(port, health_path=None)

    async def start_later():
        await asyncio.sleep(0.15)
        return await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", port)

    starter = asyncio.create_task(start_later())
    r = await health(s, client).wait_ready(time.monotonic() + 3)
    server = await starter
    server.close()
    await server.wait_closed()
    assert r.ok and not r.assumed and r.last.state is RUNNING


async def test_wait_ready_http_mode(client):
    async with http_server(200) as port:
        r = await health(svc(port), client).wait_ready(time.monotonic() + 2)
    assert r.ok and r.last.source == "http"


async def test_wait_ready_times_out_at_deadline(client):
    s = svc(free_port())
    t0 = time.monotonic()
    r = await health(s, client).wait_ready(t0 + 0.3)
    elapsed = time.monotonic() - t0
    assert not r.ok and r.last.state is STOPPED
    assert 0.25 <= elapsed < 0.5


async def test_wait_ready_clips_slow_probe_to_deadline(client):
    # A probe that would take 5 s must not push us past the deadline.
    async with http_server(hang=True) as port:
        t0 = time.monotonic()
        r = await health(svc(port), client, probe_timeout_s=5).wait_ready(t0 + 0.2)
        elapsed = time.monotonic() - t0
    assert not r.ok and elapsed < 0.5


async def test_wait_ready_not_ok_on_bad_status(client):
    async with http_server(503) as port:
        r = await health(svc(port), client).wait_ready(time.monotonic() + 0.2)
    assert not r.ok and r.last.status_code == 503


async def test_wait_ready_none_mode_is_assumed(client):
    s = svc(free_port(), readiness="none")
    r = await health(s, client).wait_ready(time.monotonic() - 1)
    assert r == ReadyResult(ok=True, assumed=True)


async def test_wait_ready_command_mode_uses_status(client):
    s = Service.model_validate(
        {
            "id": "t",
            "upstream": f"http://127.0.0.1:{free_port()}",
            "driver": "command",
            "start": ["x"],
            "stop": ["x"],
            "status": ["x"],
            "readiness": "command",
        }
    )
    d = FakeDriver(ObserveResult(UNKNOWN, "status", "exit 255", exit_code=255))
    h = health(s, client, d)

    async def flip():
        await asyncio.sleep(0.1)
        d.result = ObserveResult(RUNNING, "status", exit_code=0)

    flipper = asyncio.create_task(flip())
    r = await h.wait_ready(time.monotonic() + 2)
    await flipper
    assert r.ok and r.last.source == "status" and d.calls > 1


async def test_wait_ready_cancellation_propagates(client):
    task = asyncio.create_task(
        health(svc(free_port()), client).wait_ready(time.monotonic() + 30)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


# --- confirm_stopped ---


async def test_confirm_stopped_once_listener_closes(client):
    async with tcp_listener() as port:
        s = svc(port, health_path=None)

        h = health(s, client)
        assert (await h.observe()).state is RUNNING
    # Listener is closed now.
    o = await h.confirm_stopped(1)
    assert o.state is STOPPED


async def test_confirm_stopped_waits_for_the_listener_to_go(client):
    port = free_port()
    server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", port)
    h = health(svc(port, health_path=None), client)

    async def close_later():
        await asyncio.sleep(0.15)
        server.close()
        await server.wait_closed()

    closer = asyncio.create_task(close_later())
    t0 = time.monotonic()
    o = await h.confirm_stopped(2)
    await closer
    assert o.state is STOPPED and time.monotonic() - t0 >= 0.1


async def test_confirm_stopped_timeout_returns_last_observation(client):
    async with http_server(503) as port:
        t0 = time.monotonic()
        o = await health(svc(port), client).confirm_stopped(0.2)
        elapsed = time.monotonic() - t0
    assert o.state is UNKNOWN and o.status_code == 503
    assert 0.15 <= elapsed < 0.5


async def test_confirm_stopped_running_service_times_out(client):
    async with tcp_listener() as port:
        o = await health(svc(port, health_path=None), client).confirm_stopped(0.15)
    assert o.state is RUNNING


# --- probe() ---


async def test_probe_http_ok_and_error(client):
    async with http_server(200) as port:
        r = await probe(client, svc(port))
    assert r.ok and r.status_code == 200 and r.error is None
    async with http_server(503) as port:
        r = await probe(client, svc(port))
    assert not r.ok and r.status_code == 503 and r.error == "HTTP 503"


async def test_probe_respects_health_ok_status(client):
    async with http_server(404) as port:
        assert (await probe(client, svc(port, health_ok_status=[404]))).ok
        assert not (await probe(client, svc(port))).ok


async def test_probe_refused_has_error(client):
    r = await probe(client, svc(free_port()))
    assert not r.ok and r.error == "connection refused"


async def test_probe_null_health_path_uses_tcp(client):
    async with tcp_listener() as port:
        r = await probe(client, svc(port, health_path=None))
    assert r.ok and r.status_code is None and r.error is None
    r = await probe(client, svc(free_port(), health_path=None))
    assert not r.ok and r.error == "connection refused"


def test_is_refused_ignores_unrelated_context():
    """A reset raised while handling an earlier refusal must not read as refused."""
    from hestia.services.health_check import is_refused

    try:
        raise ConnectionRefusedError("earlier, unrelated")
    except ConnectionRefusedError:
        try:
            raise httpx.ReadError("connection reset")
        except httpx.ReadError as e:
            assert e.__context__ is not None
            assert not is_refused(e)


def test_is_refused_follows_explicit_cause():
    from hestia.services.health_check import is_refused

    try:
        try:
            raise ConnectionRefusedError()
        except ConnectionRefusedError as inner:
            raise httpx.ConnectError("refused") from inner
    except httpx.ConnectError as e:
        assert is_refused(e)
