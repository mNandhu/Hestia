"""ServiceHealth and the management health endpoint against real sockets."""

import asyncio
import contextlib
import logging
import socket
import time

import httpx
import pytest

from hestia.services.driver_base import (
    DriverDefaults,
    NoneDriver,
    Observation,
    ObserveResult,
    ReadyResult,
)
from hestia.services.health_check import ProbeErrorLog, ServiceHealth, observe_http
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


class FakeDriver(DriverDefaults):
    manages_lifecycle = True

    def __init__(self, result: ObserveResult | None = None):
        self.result = result
        self.calls = 0

    async def start(self, deadline: float | None = None) -> None: ...
    async def stop(self) -> None: ...

    async def status(self, deadline: float | None = None) -> ObserveResult | None:
        self.calls += 1
        return self.result


@pytest.fixture
async def client():
    async with httpx.AsyncClient(trust_env=False) as c:
        yield c


def health(service, client, driver=None, **kw) -> ServiceHealth:
    kw.setdefault("poll_interval_s", 0.02)
    kw.setdefault("probe_timeout_s", 0.5)
    return ServiceHealth(lambda: service, client, driver or NoneDriver(), **kw)


def http_look(service, client, timeout_s=0.5, errors=None):
    """One HTTP probe of the health path (readiness mode `http`)."""
    return observe_http(client, service, timeout_s, errors)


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
        o = await http_look(svc(port), client)
    assert o.state is RUNNING and o.source == "http"
    assert o.status_code == 200 and o.latency_ms is not None


async def test_http_503_is_unknown(client):
    async with http_server(503) as port:
        o = await http_look(svc(port), client)
    assert o.state is UNKNOWN and o.detail == "HTTP 503" and o.status_code == 503


async def test_http_404_ok_when_listed(client):
    async with http_server(404) as port:
        s = svc(port, health_ok_status=[200, 404])
        assert (await http_look(s, client)).state is RUNNING
        # …and a plain 2xx is *not* healthy once an explicit list excludes it.
    async with http_server(200) as port:
        s = svc(port, health_ok_status=[404])
        assert (await http_look(s, client)).state is UNKNOWN


async def test_http_refused_is_stopped(client):
    o = await http_look(svc(free_port()), client)
    assert o.state is STOPPED and o.source == "http"
    assert o.detail == "connection refused"


async def test_http_refused_on_localhost_both_families(client):
    # `localhost` resolves to ::1 and 127.0.0.1; both refused must still be STOPPED.
    o = await http_look(svc(free_port(), host="localhost"), client)
    assert o.state is STOPPED


async def test_dns_failure_is_unknown(client):
    o = await http_look(svc(host="nonexistent.invalid"), client)
    assert o.state is UNKNOWN and o.source == "http"


async def test_http_timeout_is_unknown(client):
    async with http_server(hang=True) as port:
        t0 = time.monotonic()
        o = await http_look(svc(port), client, 0.15)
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


async def test_observe_never_raises_on_closed_client(caplog):
    c = httpx.AsyncClient(trust_env=False)
    await c.aclose()
    o = await http_look(svc(free_port()), c)
    assert o.state is UNKNOWN and o.source == "http"
    assert not [r for r in caplog.records if r.levelname == "ERROR"]  # expected


class _BuggyTransport(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request):
        raise ValueError("a bug, not the upstream")


async def test_unexpected_http_error_is_unknown_but_logged(caplog):
    async with httpx.AsyncClient(transport=_BuggyTransport()) as c:
        o = await http_look(svc(free_port()), c)
    assert o.state is UNKNOWN and "ValueError" in o.detail
    [rec] = [r for r in caplog.records if r.levelname == "ERROR"]
    assert rec.exc_info is not None and "HTTP observation failed" in rec.message


async def test_unexpected_tcp_error_is_unknown_but_logged(client, caplog, monkeypatch):
    async def buggy(host, port):
        raise ValueError("a bug, not the upstream")

    monkeypatch.setattr("hestia.services.health_check._connect_any", buggy)
    o = await health(svc(free_port(), health_path=None), client).observe()
    assert o.state is UNKNOWN and "ValueError" in o.detail
    [rec] = [r for r in caplog.records if r.levelname == "ERROR"]
    assert rec.exc_info is not None and "TCP observation failed" in rec.message


async def test_unexpected_errors_are_logged_rate_limited(caplog):
    # The first traceback, then at most one per interval per service: a
    # readiness poll every 0.5 s must not flood the log.
    now = [1000.0]
    errors = ProbeErrorLog(interval_s=600, clock=lambda: now[0])
    async with httpx.AsyncClient(transport=_BuggyTransport()) as c:
        s = svc(free_port())
        for _ in range(3):
            assert (await http_look(s, c, errors=errors)).state is UNKNOWN
        assert len([r for r in caplog.records if r.levelname == "ERROR"]) == 1
        now[0] += 601
        assert (await http_look(s, c, errors=errors)).state is UNKNOWN
    recs = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(recs) == 2 and recs[1].exc_info is not None
    assert "2 more since" in recs[1].getMessage()


class _Explode(logging.Filter):
    def filter(self, record):
        raise RuntimeError("a broken log filter")


@pytest.mark.parametrize("health_path", ["/", None])
async def test_a_logging_failure_never_escapes_the_probe(
    client, monkeypatch, health_path
):
    async def buggy(host, port):
        raise ValueError("a bug, not the upstream")

    monkeypatch.setattr("hestia.services.health_check._connect_any", buggy)
    logger = logging.getLogger("hestia.services.health_check")
    logger.addFilter(_Explode())
    try:
        async with httpx.AsyncClient(transport=_BuggyTransport()) as c:
            s = svc(free_port(), health_path=health_path)
            if health_path:
                o = await http_look(s, c)
            else:
                o = await health(s, client).observe()
    finally:
        logger.filters.clear()
    assert o.state is UNKNOWN and "ValueError" in o.detail


# --- status precedence ---


async def test_status_overrides_endpoint(client):
    # The endpoint is refused (STOPPED) but `status` says RUNNING: status wins.
    fake = ObserveResult(RUNNING, "status", "exit 0", exit_code=0)
    d = FakeDriver(fake)
    o = await health(svc(free_port()), client, d).observe()
    assert o is fake and d.calls == 1


async def test_liveness_without_status_is_tcp_never_http(client):
    # A service that is up may answer its health path with 503 (or 404):
    # liveness is a TCP connect, not the readiness probe.
    async with http_server(503) as port:
        o = await health(svc(port), client, FakeDriver(None)).observe()
    assert o.state is RUNNING and o.source == "tcp"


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
    r = await health(s, client).wait_ready(time.monotonic() + 1)
    assert r == ReadyResult(ok=True, assumed=True)


async def test_wait_ready_none_mode_past_the_deadline_is_not_ready(client):
    # The start command ran past start_timeout_s: nothing is assumed then.
    s = svc(free_port(), readiness="none")
    r = await health(s, client).wait_ready(time.monotonic() - 1)
    assert r == ReadyResult(ok=False)


async def test_assess_none_mode_is_liveness_never_http(client):
    # A `none` service may not answer 2xx at its (default) health path: an
    # assessment asks `status`, else TCP, and readiness is assumed.
    async with http_server(404) as port:
        a = await health(svc(port, readiness="none"), client).assess()
    assert a.ready and a.assumed
    assert (a.observation.state, a.observation.source) == (RUNNING, "tcp")
    driver = FakeDriver(ObserveResult(STOPPED, "status", exit_code=3))
    a = await health(svc(free_port(), readiness="none"), client, driver).assess()
    assert not a.ready and a.assumed
    assert (a.observation.state, a.observation.source, driver.calls) == (
        STOPPED,
        "status",
        1,
    )


async def test_assess_http_ready_takes_one_look(client):
    driver = FakeDriver(ObserveResult(STOPPED, "status", exit_code=3))
    async with http_server(200) as port:
        a = await health(svc(port), client, driver).assess()
    assert a.ready and not a.assumed and a.observation.source == "http"
    assert driver.calls == 0  # readiness passed: no liveness look


async def test_assess_http_not_ready_but_up(client):
    # HTTP 503, no status command: liveness is a TCP connect, which succeeds.
    async with http_server(503) as port:
        a = await health(svc(port), client).assess()
    assert not a.ready
    assert (a.observation.state, a.observation.source) == (RUNNING, "tcp")
    a = await health(svc(free_port()), client).assess()
    assert not a.ready and a.observation.state is STOPPED


async def test_assess_command_mode_looks_once(client):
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
    a = await health(s, client, d).assess()
    assert not a.ready and a.observation.state is UNKNOWN and d.calls == 1


async def test_assess_is_bounded_and_never_raises(client):
    # A status command stuck (e.g. behind a full command cap): the whole
    # assessment ends at its own deadline, undecided.
    s = Service.model_validate(
        {
            "id": "t",
            "upstream": f"http://127.0.0.1:{free_port()}",
            "driver": "command",
            "start": ["x"],
            "stop": ["x"],
            "status": ["x"],
            "command_timeout_s": 0.1,
        }
    )
    t0 = time.monotonic()
    a = await health(s, client, _HangingStatus(), probe_timeout_s=0.1).assess()
    assert not a.ready and a.observation.state is UNKNOWN
    assert time.monotonic() - t0 < 0.5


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
    # Still answering (503 on its health path): liveness says running.
    async with http_server(503) as port:
        t0 = time.monotonic()
        o = await health(svc(port), client).confirm_stopped(0.2)
        elapsed = time.monotonic() - t0
    assert o.state is RUNNING and o.source == "tcp"
    assert 0.15 <= elapsed < 0.5


class _HangingStatus(FakeDriver):
    async def status(self, deadline: float | None = None) -> ObserveResult | None:
        await asyncio.Event().wait()
        return None


async def test_confirm_stopped_timeout_is_labelled_by_the_status_command(client):
    s = Service.model_validate(
        {
            "id": "t",
            "upstream": f"http://127.0.0.1:{free_port()}",
            "driver": "command",
            "start": ["x"],
            "stop": ["x"],
            "status": ["x"],
        }
    )
    o = await health(s, client, _HangingStatus()).confirm_stopped(0.05)
    assert o == ObserveResult(UNKNOWN, "status", "timeout", at=o.at)


async def test_confirm_stopped_running_service_times_out(client):
    async with tcp_listener() as port:
        o = await health(svc(port, health_path=None), client).confirm_stopped(0.15)
    assert o.state is RUNNING


# --- management health endpoint ---


async def get_health_view(make_client, service):
    config = {
        "services": {service.id: service.model_dump(exclude={"id"}, exclude_unset=True)}
    }
    async with make_client(httpx.AsyncHTTPTransport(), config) as (client, _):
        response = await client.get(f"/api/v1/services/{service.id}/health")
    assert response.status_code == 200
    body = response.json()
    assert body.pop("id") == service.id
    latency = body.pop("latency_ms")
    assert isinstance(latency, float) and latency >= 0
    return body


async def test_probe_http_ok_and_error(make_client):
    async with http_server(200) as port:
        r = await get_health_view(make_client, svc(port))
    assert r == {"ok": True, "status_code": 200, "error": None}
    async with http_server(503) as port:
        r = await get_health_view(make_client, svc(port))
    assert r == {"ok": False, "status_code": 503, "error": "HTTP 503"}


async def test_probe_respects_health_ok_status(make_client):
    async with http_server(404) as port:
        r = await get_health_view(make_client, svc(port, health_ok_status=[404]))
        assert r == {"ok": True, "status_code": 404, "error": None}
        r = await get_health_view(make_client, svc(port))
        assert r == {"ok": False, "status_code": 404, "error": "HTTP 404"}


async def test_probe_refused_has_error(make_client):
    r = await get_health_view(make_client, svc(free_port()))
    assert r == {"ok": False, "status_code": None, "error": "connection refused"}


async def test_probe_null_health_path_uses_tcp(make_client):
    async with tcp_listener() as port:
        r = await get_health_view(make_client, svc(port, health_path=None))
    assert r == {"ok": True, "status_code": None, "error": None}
    r = await get_health_view(make_client, svc(free_port(), health_path=None))
    assert r == {"ok": False, "status_code": None, "error": "connection refused"}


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


async def test_an_http_look_waits_for_the_tunnel_first():
    # Boot: the tunnel and the first look start together (D30). A look that
    # doesn't wait sees the tunnel's port refuse and calls a running service
    # "up but not ready".
    up = asyncio.Event()

    async def tunnel_up(timeout_s: float) -> None:
        assert timeout_s <= 0.5
        await asyncio.sleep(0.05)
        up.set()

    transport = httpx.MockTransport(
        lambda r: httpx.Response(200 if up.is_set() else 502)
    )
    async with httpx.AsyncClient(transport=transport) as c:
        h = health(svc(1, health_path="/ok"), c, upstream_ready=tunnel_up)
        a = await h.assess()
    assert a.ready
