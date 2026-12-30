"""Websocket proxy (P5.1) through real uvicorn on both hops: a tiny ASGI
websocket upstream, Hestia in front, and a `websockets` client."""

import asyncio
import json
import socket

import pytest
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from hestia.core.config import Settings
from hestia.main import create_app
from hestia.services.proxy_socket import _connect
from hestia.services.registry import Registry

from command_service import Marker

DEADLINE_S = 5


class Upstream:
    """`/base/echo` accepts (choosing the first offered subprotocol), sends the
    handshake it saw as JSON, then echoes. `close:<code>` closes with that code,
    `boom` raises (the connection drops without a close frame). `/base/deny`
    refuses with 403, `/base/redirect` with a 302 elsewhere, and `/base/stall`
    never answers. Records each session's disconnect code and reason."""

    def __init__(self) -> None:
        self.connections = 0
        self.disconnects: list[int] = []
        self.reasons: list[str] = []
        self.closed = asyncio.Event()
        self.unstall = asyncio.Event()  # set at teardown

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "websocket":
            return
        self.connections += 1
        await receive()  # websocket.connect
        if scope["path"].endswith("/stall"):
            await self.unstall.wait()
            return
        if scope["path"].endswith("/redirect"):
            await send(
                {
                    "type": "websocket.http.response.start",
                    "status": 302,
                    "headers": [(b"location", b"ws://elsewhere.invalid/x")],
                }
            )
            await send({"type": "websocket.http.response.body", "body": b""})
            return
        if scope["path"].endswith("/deny"):
            await send(
                {
                    "type": "websocket.http.response.start",
                    "status": 403,
                    "headers": [(b"content-type", b"text/plain"), (b"x-why", b"no")],
                }
            )
            await send({"type": "websocket.http.response.body", "body": b"nope"})
            return
        offered = scope.get("subprotocols") or []
        await send(
            {
                "type": "websocket.accept",
                "subprotocol": offered[0] if offered else None,
                "headers": [
                    (b"x-up", b"1"),
                    (b"set-cookie", b"up=1"),
                    (b"set-cookie", b"hestia_session=forged; Path=/"),
                ],
            }
        )
        headers = {}
        for k, v in scope["headers"]:
            headers.setdefault(k.decode(), []).append(v.decode())
        await send(
            {
                "type": "websocket.send",
                "text": json.dumps(
                    {
                        "raw_path": scope["raw_path"].decode(),
                        "query": scope["query_string"].decode(),
                        "subprotocols": offered,
                        "headers": headers,
                    }
                ),
            }
        )
        try:
            while True:
                message = await receive()
                if message["type"] == "websocket.disconnect":
                    self.disconnects.append(message["code"])
                    self.reasons.append(message.get("reason") or "")
                    return
                text = message.get("text")
                if text == "boom":
                    raise RuntimeError("upstream broke")
                if text and text.startswith("close:"):
                    await send(
                        {
                            "type": "websocket.close",
                            "code": int(text.split(":")[1]),
                            "reason": "bye",
                        }
                    )
                    return
                if text is not None:
                    await send({"type": "websocket.send", "text": text})
                else:
                    await send({"type": "websocket.send", "bytes": message["bytes"]})
        finally:
            self.closed.set()


async def _start(app, lifespan="off"):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    # proxy_headers off, as `hestia serve` runs the proxy listener.
    server = uvicorn.Server(
        uvicorn.Config(app, log_config=None, lifespan=lifespan, proxy_headers=False)
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        await asyncio.sleep(0.01)
    return sock.getsockname()[1], server, task


class Hops:
    def __init__(self, port, app, upstream, server):
        self.url = f"ws://127.0.0.1:{port}/services"
        self.app = app
        self.upstream = upstream
        self.server = server

    def lifecycle(self, service_id: str):
        return self.app.state.runtime.instance(service_id).lifecycle

    def metrics(self, service_id: str):
        return self.app.state.runtime.metrics._service(service_id)

    async def settled(self, service_id: str) -> None:
        """Until the socket's lease is back."""
        async with asyncio.timeout(DEADLINE_S):
            while self.lifecycle(service_id).in_flight:
                await asyncio.sleep(0.01)


@pytest.fixture
async def hops(tmp_path):
    upstream = Upstream()
    up_port, up_server, up_task = await _start(upstream)
    marker = Marker(tmp_path)
    services = {
        "echo": {"upstream": f"http://127.0.0.1:{up_port}/base"},
        # Nothing listens on port 9 (discard) on test machines.
        "gone": {"upstream": "http://127.0.0.1:9", "timeouts": {"connect_s": 2}},
        "failing": marker.service(start_exit=1, upstream=f"http://127.0.0.1:{up_port}"),
        "woken": Marker(tmp_path, "woken").service(
            upstream=f"http://127.0.0.1:{up_port}/base"
        ),
        "slow": Marker(tmp_path, "slow").service(
            start_delay_s=30, upstream=f"http://127.0.0.1:{up_port}/base"
        ),
    }
    reg = Registry.from_dict({"services": services})
    app = create_app(Settings(home=tmp_path), reg)
    port, server, task = await _start(app, lifespan="on")
    yield Hops(port, app, upstream, server)
    upstream.unstall.set()
    for s, t in ((server, task), (up_server, up_task)):
        s.should_exit = True
        await t


async def test_messages_and_handshake_pass_through(hops, caplog):
    async with connect(
        hops.url + "/echo/ws%2Fx//y?clientId=abc&a=%2F",
        subprotocols=["graphql-ws", "other"],
        additional_headers={
            "Origin": "http://browser.test",
            "Cookie": "hestia_session=secret; app=1",
            "X-Forwarded-For": "6.6.6.6",
        },
    ) as ws:
        seen = json.loads(await ws.recv())
        assert seen["raw_path"] == "/base/ws%2Fx//y"
        assert seen["query"] == "clientId=abc&a=%2F"
        assert seen["subprotocols"] == ["graphql-ws", "other"]
        h = seen["headers"]
        assert h["origin"] == ["http://browser.test"]
        assert h["cookie"] == ["app=1"]
        assert h["x-forwarded-for"] == ["127.0.0.1"]
        assert h["x-forwarded-proto"] == ["http"]
        assert h["x-forwarded-prefix"] == ["/services/echo"]
        assert "user-agent" in h  # the client's own

        assert ws.subprotocol == "graphql-ws"
        assert ws.response.headers["x-up"] == "1"
        # The upstream can't set Hestia's session cookie (D26).
        assert ws.response.headers.get_all("set-cookie") == ["up=1"]

        assert hops.lifecycle("echo").in_flight == 1
        await ws.send("hello")
        assert await ws.recv() == "hello"
        await ws.send(b"\x00\x01")
        assert await ws.recv() == b"\x00\x01"

    await hops.settled("echo")
    assert hops.upstream.disconnects == [1000]
    assert hops.metrics("echo").requests_total == 1
    assert hops.metrics("echo").errors == {}
    access = [r.getMessage() for r in caplog.records if r.name == "hestia.access"]
    assert len(access) == 1
    assert "method=WS path='/services/echo/ws%2Fx//y'" in access[0] or (
        "method=WS path='/services/echo/ws/x//y'" in access[0]
    )
    assert "status=101" in access[0] and "outcome=finished" in access[0]
    # uvicorn's own handshake lines carry the query string: filtered out.
    assert not [r for r in caplog.records if "clientId" in r.getMessage()]


async def test_client_close_code_reaches_the_upstream(hops):
    async with connect(hops.url + "/echo") as ws:
        await ws.recv()
        await ws.close(4002, "done")
    await hops.settled("echo")
    async with asyncio.timeout(DEADLINE_S):
        await hops.upstream.closed.wait()
    assert hops.upstream.disconnects == [4002]
    assert hops.upstream.reasons == ["done"]


async def test_upstream_close_code_reaches_the_client(hops):
    async with connect(hops.url + "/echo") as ws:
        await ws.recv()
        await ws.send("close:4001")
        with pytest.raises(ConnectionClosed) as e:
            await ws.recv()
    assert (e.value.rcvd.code, e.value.rcvd.reason) == (4001, "bye")
    await hops.settled("echo")


async def test_a_broken_upstream_is_a_bad_gateway_close(hops):
    async with connect(hops.url + "/echo") as ws:
        await ws.recv()
        await ws.send("boom")
        with pytest.raises(ConnectionClosed) as e:
            await ws.recv()
    assert e.value.rcvd.code == 1014
    await hops.settled("echo")
    assert hops.metrics("echo").errors == {"upstream_stream_error": 1}


async def test_a_client_that_drops_frees_the_lease(hops):
    ws = await connect(hops.url + "/echo")
    await ws.recv()
    assert hops.lifecycle("echo").in_flight == 1
    ws.transport.abort()  # no close frame
    await hops.settled("echo")
    async with asyncio.timeout(DEADLINE_S):
        await hops.upstream.closed.wait()
    # uvicorn reports a lost connection as 1005 (no status), like a close
    # frame without a code; both reach the upstream as a normal close.
    assert hops.upstream.disconnects == [1000]


async def test_server_shutdown_closes_sockets_with_service_restart(hops):
    """What `serve_listeners` does on the first signal: every connection is
    shut down; open sockets end with 1012 instead of holding the drain."""
    async with connect(hops.url + "/echo") as ws:
        await ws.recv()
        for connection in list(hops.server.server_state.connections):
            connection.shutdown()
        with pytest.raises(ConnectionClosed) as e:
            await ws.recv()
    assert e.value.rcvd.code == 1012
    await hops.settled("echo")
    async with asyncio.timeout(DEADLINE_S):
        await hops.upstream.closed.wait()
    assert hops.upstream.disconnects == [1001]


async def test_upstream_refusal_is_relayed(hops):
    with pytest.raises(InvalidStatus) as e:
        await connect(hops.url + "/echo/deny")
    r = e.value.response
    assert (r.status_code, r.body, r.headers["x-why"]) == (403, b"nope", "no")
    await hops.settled("echo")
    assert hops.metrics("echo").status_classes["4xx"] == 1


async def test_unknown_service_is_404(hops):
    with pytest.raises(InvalidStatus) as e:
        await connect(hops.url + "/nope/x")
    assert e.value.response.status_code == 404
    assert json.loads(e.value.response.body)["kind"] == "unknown_service"


async def test_unreachable_upstream_is_502(hops):
    with pytest.raises(InvalidStatus) as e:
        await connect(hops.url + "/gone")
    assert e.value.response.status_code == 502
    assert json.loads(e.value.response.body)["kind"] == "upstream_unreachable"
    assert hops.lifecycle("gone").in_flight == 0
    assert hops.metrics("gone").errors == {"upstream_unreachable": 1}


async def test_admission_error_is_a_503_with_retry_after(hops):
    with pytest.raises(InvalidStatus) as e:
        await connect(hops.url + "/failing", open_timeout=DEADLINE_S)
    r = e.value.response
    assert r.status_code == 503
    assert json.loads(r.body)["kind"] == "start_failed"
    assert hops.upstream.connections == 0


async def test_a_client_leaving_during_a_cold_start_frees_its_slot(hops):
    with pytest.raises(TimeoutError):
        await connect(hops.url + "/slow", open_timeout=0.5)
    lc = hops.lifecycle("slow")
    async with asyncio.timeout(DEADLINE_S):
        while lc.waiting:
            await asyncio.sleep(0.01)
    assert lc.in_flight == 0
    assert hops.upstream.connections == 0


async def test_upstream_redirects_are_relayed_not_followed(hops):
    # The test client must not follow it either.
    with pytest.raises(InvalidStatus) as e:
        await _connect(hops.url + "/echo/redirect")
    r = e.value.response
    assert (r.status_code, r.headers["location"]) == (302, "ws://elsewhere.invalid/x")
    assert hops.upstream.connections == 1
    await hops.settled("echo")


async def test_a_client_leaving_during_a_stalled_upstream_handshake(hops):
    with pytest.raises(TimeoutError):
        await connect(hops.url + "/echo/stall", open_timeout=0.5)
    # Freed when the client left, not after the upstream's handshake timeout.
    await hops.settled("echo")
    assert hops.metrics("echo").errors == {"client_closed": 1}


async def test_a_stop_waits_for_open_sockets_until_forced(hops):
    """An open socket keeps a manual stop draining (shown in the view) until a
    forced stop closes it (1001), then the stop goes ahead."""
    from hestia.api.views import service_view

    rt = hops.app.state.runtime
    view = lambda: service_view(rt.instance("woken"), rt.history)  # noqa: E731
    async with connect(hops.url + "/woken", open_timeout=DEADLINE_S) as ws:
        await ws.recv()
        assert (view().open_sockets, view().in_flight, view().draining) == (1, 1, None)

        draining_stop = asyncio.create_task(rt.control("woken", "stop"))
        async with asyncio.timeout(DEADLINE_S):
            while not view().draining:
                await asyncio.sleep(0.01)
        assert (view().state, view().draining) == ("stopping", "stop")
        await asyncio.sleep(0.2)
        assert not draining_stop.done()  # still waiting for the socket

        forced = await rt.control("woken", "stop", force=True)
        assert forced.ok
        with pytest.raises(ConnectionClosed) as e:
            await ws.recv()
        assert (e.value.rcvd.code, e.value.rcvd.reason) == (1001, "service stopping")
    assert (await draining_stop).ok
    await hops.settled("woken")
    v = view()
    assert (v.state, v.open_sockets, v.draining) == ("cold", 0, None)
    assert hops.upstream.disconnects[-1] == 1001


async def test_a_forced_stop_closes_open_sockets(hops):
    rt = hops.app.state.runtime
    async with connect(hops.url + "/woken", open_timeout=DEADLINE_S) as ws:
        await ws.recv()
        assert (await rt.control("woken", "stop", force=True)).ok
        with pytest.raises(ConnectionClosed) as e:
            await ws.recv()
        assert e.value.rcvd.code == 1001
    await hops.settled("woken")
    assert hops.lifecycle("woken").open_sockets == 0


async def test_a_waiting_restart_is_reported_as_such(hops):
    from hestia.api.views import service_view

    rt = hops.app.state.runtime
    view = lambda: service_view(rt.instance("woken"), rt.history)  # noqa: E731
    async with connect(hops.url + "/woken", open_timeout=DEADLINE_S) as ws:
        await ws.recv()
        restart = asyncio.create_task(rt.control("woken", "restart"))
        async with asyncio.timeout(DEADLINE_S):
            while not view().draining:
                await asyncio.sleep(0.01)
        assert view().draining == "restart"
        assert (await rt.control("woken", "restart", force=True)).ok
        with pytest.raises(ConnectionClosed):
            await ws.recv()
    assert (await restart).ok
    assert (view().state, view().draining) == ("ready", None)
