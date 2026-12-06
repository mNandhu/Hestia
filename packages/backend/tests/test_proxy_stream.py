"""ProxyResponse called directly as an ASGI app, to drive the exits a server
only takes under timing luck: a body that's never iterated."""

import asyncio

import httpx
import pytest
from starlette.requests import Request

from hestia.api.proxy import error_response
from hestia.services.lifecycle_service import Lease
from hestia.services.proxy_stream import ProxyResponse, admit

from command_service import Marker, wait_for
from fake_upstream import FakeUpstream, Stream


def _scope(spec_version: str) -> dict:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/services/ollama/x",
        "raw_path": b"/services/ollama/x",
        "query_string": b"",
        "headers": [(b"host", b"hestia.test")],
        "client": ("10.0.0.7", 5555),
        "server": ("hestia.test", 80),
    }


async def _gone() -> dict:
    return {"type": "http.disconnect"}


@pytest.mark.parametrize("spec_version", ["2.3", "2.4"])
async def test_lease_released_when_body_is_never_iterated(make_client, spec_version):
    """2.3: Starlette sees the disconnect and cancels the body task before its
    first step. 2.4: sending the response start fails. Either way the body
    generator never starts, so its `finally` can't be what releases."""
    started = False

    async def body():
        nonlocal started
        started = True
        yield b"never"

    stream = Stream(body())
    up = FakeUpstream(lambda r: httpx.Response(200, stream=stream))
    async with make_client(up) as (_, app):
        rt = app.state.runtime
        inst = rt.instance("ollama")
        scope = _scope(spec_version)

        async def send(message: dict) -> None:
            if spec_version == "2.4":
                raise OSError("client gone")
            await asyncio.sleep(0)

        response = ProxyResponse(
            inst.lifecycle,
            rt.client,
            inst.service,
            "x",
            Request(scope, _gone),
            error_response,
        )
        try:
            await response(scope, _gone, send)
        except Exception:
            pass  # 2.4: starlette's ClientDisconnect
        assert len(up.requests) == 1, "the request was forwarded"
        assert not started
        assert inst.lifecycle.in_flight == 0
        assert stream.closed


async def test_response_never_called_takes_no_lease(make_client):
    up = FakeUpstream()
    async with make_client(up) as (_, app):
        rt = app.state.runtime
        inst = rt.instance("ollama")
        scope = _scope("2.3")
        ProxyResponse(
            inst.lifecycle,
            rt.client,
            inst.service,
            "x",
            Request(scope, _gone),
            error_response,
        )
        assert inst.lifecycle.in_flight == 0 and up.requests == []


class GatedCloseStream(Stream):
    """A response stream whose close blocks until the test lets it finish."""

    def __init__(self, gen):
        super().__init__(gen)
        self.close_entered = asyncio.Event()
        self.close_gate = asyncio.Event()

    async def aclose(self) -> None:
        self.close_entered.set()
        await self.close_gate.wait()
        await super().aclose()


async def test_lease_is_held_until_the_upstream_has_closed(make_client, tmp_path):
    """The service isn't idle while its upstream connection is still closing:
    the idle monitor must not be able to stop it in that window."""
    m = Marker(tmp_path)

    async def body():
        yield b"ok"

    stream = GatedCloseStream(body())
    up = FakeUpstream(lambda r: httpx.Response(200, stream=stream))
    services = {"services": {"cmd": m.service(idle_timeout_s=None)}}
    async with make_client(up, services) as (c, app):
        lc = app.state.runtime.instance("cmd").lifecycle
        request = asyncio.create_task(c.get("/services/cmd/x"))
        await asyncio.wait_for(stream.close_entered.wait(), 5)
        assert lc.in_flight == 1
        assert await lc.stop_if_idle(0) is False
        assert lc.state == "ready" and m.stops == 0

        stream.close_gate.set()
        r = await asyncio.wait_for(request, 5)
        assert r.status_code == 200 and r.content == b"ok"
        assert stream.closed and lc.in_flight == 0
        assert await lc.stop_if_idle(0) is True  # idle only now


async def test_lease_is_held_until_close_when_the_body_is_never_iterated(
    make_client,
):
    stream = GatedCloseStream(iter(()))  # never iterated
    up = FakeUpstream(lambda r: httpx.Response(200, stream=stream))
    async with make_client(up) as (_, app):
        rt = app.state.runtime
        inst = rt.instance("ollama")
        scope = _scope("2.4")

        async def send(message: dict) -> None:
            raise OSError("client gone")

        response = ProxyResponse(
            inst.lifecycle,
            rt.client,
            inst.service,
            "x",
            Request(scope, _gone),
            error_response,
        )
        done = asyncio.create_task(response(scope, _gone, send))
        await asyncio.wait_for(stream.close_entered.wait(), 5)
        assert inst.lifecycle.in_flight == 1  # still closing: still busy
        stream.close_gate.set()
        await asyncio.gather(done, return_exceptions=True)
        assert stream.closed and inst.lifecycle.in_flight == 0


class _Settable:
    """Just enough lifecycle for `admit`: waits on `go`, then grants a lease."""

    class service:
        id = "stub"

    manages_lifecycle = True
    state = "cold"

    def __init__(self, go: asyncio.Event):
        self.go = go
        self.granted = 0
        self.in_flight = 0

    async def acquire(self) -> Lease:
        await self.go.wait()
        self.granted += 1
        self.in_flight += 1
        return Lease(self)  # type: ignore[arg-type]

    def _release(self) -> None:
        self.in_flight -= 1


def _receive_that_disconnects_on(go: asyncio.Event):
    """A bodyless request: an empty body, then a disconnect once `go` is set."""
    sent_body = False

    async def receive() -> dict:
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await go.wait()
        return {"type": "http.disconnect"}

    return receive


@pytest.mark.parametrize("content_length", [None, b"000"])
async def test_disconnect_in_the_same_turn_as_readiness_is_not_forwarded(
    make_client, content_length
):
    """Both the start and the disconnect are released by one event, so by the time
    `admit` looks, the lease was granted *and* the client is gone. The client
    wins: nothing is forwarded and the lease goes back."""
    go = asyncio.Event()
    lifecycle = _Settable(go)
    receive = _receive_that_disconnects_on(go)
    up = FakeUpstream()
    async with make_client(up) as (_, app):
        rt = app.state.runtime
        inst = rt.instance("ollama")
        scope = _scope("2.3")
        if content_length is not None:
            scope["headers"].append((b"content-length", content_length))
        request = Request(scope, receive)

        # `admit` alone.
        admitting = asyncio.create_task(admit(lifecycle, request, receive))  # type: ignore[arg-type]
        for _ in range(3):
            await asyncio.sleep(0)  # let it park on both futures
        go.set()
        assert await asyncio.wait_for(admitting, 5) is None
        await wait_for(lambda: lifecycle.in_flight == 0)
        assert lifecycle.granted == 1  # the lease really was granted, then returned

        # The whole response: never reaches the upstream.
        go2 = asyncio.Event()
        lifecycle2 = _Settable(go2)
        receive2 = _receive_that_disconnects_on(go2)
        response = ProxyResponse(
            lifecycle2,  # type: ignore[arg-type]
            rt.client,
            inst.service,
            "x",
            Request(scope, receive2),
            error_response,
        )

        async def send(message: dict) -> None:
            raise AssertionError(f"nothing should be sent: {message}")

        calling = asyncio.create_task(response(scope, receive2, send))
        for _ in range(3):
            await asyncio.sleep(0)
        go2.set()
        await asyncio.wait_for(calling, 5)
        await wait_for(lambda: lifecycle2.in_flight == 0)
        assert lifecycle2.granted == 1 and up.requests == []


async def test_lease_is_held_while_a_disconnect_closes_the_upstream(make_client):
    """Client leaves mid-stream: the relay is cancelled and closes the upstream
    in a shielded scope. The lease must outlive that close."""

    async def body():
        yield b"a"
        await asyncio.Event().wait()  # the upstream stalls; only the cancel ends it

    stream = GatedCloseStream(body())
    up = FakeUpstream(lambda r: httpx.Response(200, stream=stream))
    gone, sent = asyncio.Event(), asyncio.Event()

    async def receive() -> dict:
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.body":
            sent.set()

    async with make_client(up) as (_, app):
        rt = app.state.runtime
        inst = rt.instance("ollama")
        scope = _scope("2.3")  # starlette watches `receive` for the disconnect
        response = ProxyResponse(
            inst.lifecycle,
            rt.client,
            inst.service,
            "x",
            Request(scope, receive),
            error_response,
            record_request=lambda status, error, duration: rt.metrics.record_request(
                "ollama", status, error, duration
            ),
        )
        done = asyncio.create_task(response(scope, receive, send))
        await asyncio.wait_for(sent.wait(), 5)
        assert inst.lifecycle.in_flight == 1
        gone.set()
        await asyncio.wait_for(stream.close_entered.wait(), 5)
        assert inst.lifecycle.in_flight == 1  # closing: still busy
        stream.close_gate.set()
        await asyncio.wait_for(done, 5)
        assert stream.closed and inst.lifecycle.in_flight == 0
        counters = rt.metrics.snapshot()["services"]["ollama"]
        assert counters["status_classes"]["2xx"] == 1
        assert counters["errors"] == {"client_closed": 1}


async def test_cancelled_request_is_recorded_as_client_closed(make_client):
    """Cancelled mid-stream (e.g. shutdown): metrics still name an error kind."""

    async def body():
        yield b"a"
        await asyncio.Event().wait()

    up = FakeUpstream(lambda r: httpx.Response(200, stream=Stream(body())))
    sent = asyncio.Event()

    async def receive() -> dict:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.body":
            sent.set()

    async with make_client(up) as (_, app):
        rt = app.state.runtime
        inst = rt.instance("ollama")
        scope = _scope("2.3")
        response = ProxyResponse(
            inst.lifecycle,
            rt.client,
            inst.service,
            "x",
            Request(scope, receive),
            error_response,
            record_request=lambda status, error, duration: rt.metrics.record_request(
                "ollama", status, error, duration
            ),
        )
        task = asyncio.create_task(response(scope, receive, send))
        await asyncio.wait_for(sent.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert inst.lifecycle.in_flight == 0
        counters = rt.metrics.snapshot()["services"]["ollama"]
        assert counters["errors"] == {"client_closed": 1}
