"""Lifecycle through a real uvicorn server: the cases ASGITransport can't show
(open streams, client disconnects)."""

import asyncio
import os
import signal
import socket
import sys
import textwrap

import httpx
import pytest
import uvicorn

from hestia.core.config import Settings
from hestia.main import create_app
from hestia.services.registry import Registry

from command_service import Marker, wait_for
from fake_upstream import FakeUpstream, Stream


@pytest.fixture
async def serve(tmp_path):
    servers = []

    async def _serve(up: httpx.AsyncBaseTransport | None, services: dict, **settings):
        app = create_app(
            Settings(home=tmp_path, **settings), Registry.from_dict(services), up
        )
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, lifespan="on"))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            await asyncio.sleep(0.01)
        servers.append((server, task))
        return f"http://127.0.0.1:{sock.getsockname()[1]}", app

    yield _serve
    for server, task in servers:
        server.should_exit = True
        await task


async def test_idle_monitor_never_stops_a_service_with_an_open_stream(serve, tmp_path):
    m = Marker(tmp_path)
    gate = asyncio.Event()

    async def body():
        yield b"first"
        await gate.wait()
        yield b"last"

    stream = Stream(body())
    up = FakeUpstream(lambda r: httpx.Response(200, stream=stream))
    services = {"services": {"cmd": m.service(idle_timeout_s=0.1)}}
    base, app = await serve(up, services, idle_check_interval_s=0.02)
    lc = app.state.runtime.instance("cmd").lifecycle

    async with httpx.AsyncClient(base_url=base, timeout=5) as c:
        async with c.stream("GET", "/services/cmd/chat") as r:
            chunks = r.aiter_raw()
            assert await anext(chunks) == b"first"
            # Many idle timeouts and monitor ticks pass while the stream is open.
            await asyncio.sleep(0.4)
            assert lc.state == "ready" and lc.in_flight == 1 and lc.idle_for() == 0
            assert m.up and m.stops == 0
            gate.set()
            assert b"".join([x async for x in chunks]) == b"last"

    # Stream closed: now the idle clock runs and the monitor stops it.
    await wait_for(lambda: lc.state == "cold")
    assert stream.closed and not m.up and m.stops == 1


async def test_disconnect_while_waiting_for_start_frees_the_slot(serve, tmp_path):
    m = Marker(tmp_path)
    gate = tmp_path / "start.go"
    services = {"services": {"cmd": m.service(start_gate=gate)}}
    base, app = await serve(FakeUpstream(), services)
    lc = app.state.runtime.instance("cmd").lifecycle

    async with httpx.AsyncClient(base_url=base, timeout=5) as gone:
        waiting = asyncio.create_task(gone.get("/services/cmd/x"))
        await wait_for(lambda: lc.waiting == 1)
        waiting.cancel()  # the client gives up and closes its connection
        await asyncio.gather(waiting, return_exceptions=True)

    # Hestia notices; the start (held by the gate) keeps going.
    await wait_for(lambda: lc.waiting == 0)
    assert lc.state == "starting" and lc.in_flight == 0

    gate.touch()
    async with httpx.AsyncClient(base_url=base, timeout=5) as c:
        r = await c.get("/services/cmd/y")
    assert r.status_code == 200
    assert m.starts == 1 and lc.in_flight == 0


class RecordingUpstream(httpx.AsyncBaseTransport):
    """Upstream that never buffers: it records each request-body chunk the
    moment it arrives, and answers only once the body has ended (as a real
    httpx transport would). The reply is two chunks, the second held back until
    `release` is set, so a test can see the response streaming."""

    def __init__(self):
        self.calls = 0
        self.received: list[bytes] = []
        self.body_done = False
        self.release = asyncio.Event()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        async for chunk in request.stream:
            self.received.append(chunk)
        self.body_done = True

        async def reply():
            yield b"r1"
            await self.release.wait()
            yield b"r2"

        return httpx.Response(200, stream=Stream(reply()))


class RawClient:
    """Plain-socket HTTP/1.1 client: httpx sends a whole request body before it
    reads the response, so it can't show the two flowing at once."""

    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer

    @classmethod
    async def connect(cls, base: str) -> "RawClient":
        host, port = base.removeprefix("http://").split(":")
        return cls(*await asyncio.open_connection(host, int(port)))

    async def send_chunk(self, data: bytes) -> None:
        self.writer.write(b"%x\r\n%s\r\n" % (len(data), data))
        await self.writer.drain()

    async def read_head(self) -> bytes:
        return await self.reader.readuntil(b"\r\n\r\n")

    async def read_chunk(self) -> bytes:
        size = int((await self.reader.readline()).strip(), 16)
        data = await self.reader.readexactly(size)
        await self.reader.readexactly(2)
        return data

    async def close(self) -> None:
        self.writer.close()
        await asyncio.gather(self.writer.wait_closed(), return_exceptions=True)


async def test_cold_post_streams_its_body_after_the_start(serve, tmp_path):
    m = Marker(tmp_path)
    gate = tmp_path / "start.go"
    up = RecordingUpstream()
    services = {"services": {"cmd": m.service(start_gate=gate)}}
    base, app = await serve(up, services)
    lc = app.state.runtime.instance("cmd").lifecycle

    async def within(coro):
        return await asyncio.wait_for(coro, 5)

    async def received(expected: list[bytes]) -> None:
        await wait_for(lambda: up.received == expected)

    client = await RawClient.connect(base)
    try:
        client.writer.write(
            b"POST /services/cmd/up HTTP/1.1\r\nHost: x\r\n"
            b"Transfer-Encoding: chunked\r\n\r\n"
        )
        await client.send_chunk(b"one")
        # The request is parked on the cold service; its body goes nowhere yet.
        await wait_for(lambda: lc.waiting == 1)
        await wait_for(lambda: m.starts == 1)
        await asyncio.sleep(0.1)  # nothing may leak upstream in this window
        assert up.calls == 0 and up.received == []
        assert lc.state == "starting"

        gate.touch()  # the service becomes ready
        # The chunk sent while cold arrives upstream, and the body is still
        # open: the proxy forwards chunk by chunk instead of buffering it.
        await received([b"one"])
        assert up.calls == 1 and not up.body_done

        await client.send_chunk(b"two")
        await received([b"one", b"two"])
        assert not up.body_done and lc.in_flight == 1

        client.writer.write(b"0\r\n\r\n")  # end of request body
        await client.writer.drain()
        assert (await within(client.read_head())).startswith(b"HTTP/1.1 200")
        # The response streams back while the upstream is still producing it.
        assert await within(client.read_chunk()) == b"r1"
        assert up.body_done and lc.in_flight == 1
        up.release.set()
        assert await within(client.read_chunk()) == b"r2"
        assert await within(client.read_chunk()) == b""  # end of response
    finally:
        await client.close()

    await wait_for(lambda: lc.in_flight == 0)
    assert up.calls == 1 and m.starts == 1


TCP_SERVER = textwrap.dedent(
    """
    import http.server, os, sys, time
    port, gate, log = int(sys.argv[1]), sys.argv[2], sys.argv[3]
    while not os.path.exists(gate):  # not listening until the test says so
        time.sleep(0.02)

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            with open(log, "a") as f:
                f.write(self.command + " " + self.path + "\\n")
            body = b"hello-tcp"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    http.server.ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
    """
)


async def test_cold_start_is_gated_on_tcp_readiness(serve, tmp_path):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    script, gate = tmp_path / "server.py", tmp_path / "listen.go"
    pidfile, log = tmp_path / "server.pid", tmp_path / "requests.log"
    script.write_text(TCP_SERVER)
    # `start` returns once the server is launched, long before it listens.
    launch = '"$1" "$2" "$3" "$4" "$5" >/dev/null 2>&1 </dev/null & echo $! > "$6"'
    service = {
        "upstream": f"http://127.0.0.1:{port}",
        "driver": "command",
        "health_path": None,
        "readiness": "tcp",
        "start": [
            "sh",
            "-c",
            launch,
            "sh",
            sys.executable,
            str(script),
            str(port),
            str(gate),
            str(log),
            str(pidfile),
        ],  # fmt: skip
        "stop": ["sh", "-c", 'kill "$(cat "$1")"', "sh", str(pidfile)],
        "start_timeout_s": 10,
        "command_timeout_s": 5,
        "idle_timeout_s": None,
    }
    try:
        base, app = await serve(None, {"services": {"srv": service}})
        lc = app.state.runtime.instance("srv").lifecycle
        await wait_for(lambda: lc.state == "cold")  # boot: nothing listens

        async with httpx.AsyncClient(base_url=base, timeout=10) as c:
            request = asyncio.create_task(c.get("/services/srv/x"))
            await wait_for(lambda: pidfile.exists() and lc.waiting == 1)
            await asyncio.sleep(0.2)  # the process runs but the port is closed
            assert not request.done() and lc.state == "starting"
            assert not log.exists()

            gate.touch()  # the port opens; the next TCP poll sees it
            r = await asyncio.wait_for(request, 5)
        assert r.status_code == 200 and r.text == "hello-tcp"
        assert log.read_text().splitlines() == ["GET /x"]  # no HTTP probe
        assert lc.state == "ready" and lc.in_flight == 0
    finally:
        if pidfile.exists():
            try:
                os.kill(int(pidfile.read_text()), signal.SIGKILL)
            except (ProcessLookupError, ValueError):
                pass
