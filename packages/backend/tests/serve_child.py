"""`serve_listeners` in a process of its own, for test_serve_live.py: the
signals that test sends reach this process, never pytest.

    python serve_child.py HOME GATE

`HOME` holds `hestia.yml`. Both listeners bind port 0; once each is up this
prints `listening proxy <port>` / `listening admin <port>`, and
`listening port <port>` for a service's own port (D32). After every signal
handled it prints `signalled`. `GATE` holds one call until the test writes a
line to stdin, printing `gate` when it is entered: `render` (a config write's
render, in its worker thread), `open` (`Runtime.open`, during the proxy's
startup) or `close` (closing a `/held` upstream response). `pending` instead
signals twice from inside uvicorn, right after it creates the task for a
`/pending` request and before that task first runs.

The upstream answers `/stream` and `/held` with one chunk, then nothing until
the request is closed; `/flood` with 64 KiB chunks for ever (printing
`stalled` once the downstream client stopped taking them). Closing `/held` and
`/held-flood` (the same chunks) passes the `close` gate. `/where` with its path and
`X-Forwarded-Prefix`. `/cancelled` answers by
raising CancelledError. When `serve_listeners` returns this prints
`result <json>`: what the test checks about the runtime it left behind."""

import asyncio
import json
import sys
import time
from pathlib import Path

import httpx
import uvicorn
from uvicorn.protocols.http.httptools_impl import HttpToolsProtocol

from hestia.cli import serve_listeners
from hestia.core.config import Settings
from hestia.main import create_app
from hestia.services import config_store

from fake_upstream import FakeUpstream, Stream

API_KEY = "test-key"
CHUNK = b"x" * 65536


def say(line: str) -> None:
    print(line, flush=True)


def wait_for_the_test() -> None:
    say("gate")
    if not sys.stdin.readline():
        raise AssertionError("the test closed stdin without releasing the gate")


streams: list[Stream] = []
rt = None
gate = ""


def in_flight() -> int | None:
    inst = rt.instances.get("plain")
    return inst.lifecycle.in_flight if inst else None


class HeldClose(Stream):
    """Closing waits for the test (gate `close`), then records the lease
    count it saw: the lease must still be held while the upstream closes."""

    in_flight_at_close = None

    async def aclose(self) -> None:
        if gate == "close":
            await asyncio.to_thread(wait_for_the_test)
        self.in_flight_at_close = in_flight()
        self.closed = True


async def _forever():
    yield b"first\n"
    await asyncio.Event().wait()


last_flood = 0.0


async def _flood():
    global last_flood
    while True:
        last_flood = time.monotonic()
        yield CHUNK
        await asyncio.sleep(0)


async def _report_stall() -> None:
    while time.monotonic() - last_flood < 0.5:
        await asyncio.sleep(0.1)
    say("stalled")


def upstream(request: httpx.Request) -> httpx.Response:
    global last_flood
    path = request.url.path
    if path.endswith("/stream"):
        streams.append(Stream(_forever()))
    elif path.endswith("/held"):
        streams.append(HeldClose(_forever()))
    elif path.endswith("/flood") or path.endswith("/held-flood"):
        flood = _flood()
        streams.append(HeldClose(flood) if "held" in path else Stream(flood))
        last_flood = time.monotonic()
        asyncio.get_running_loop().create_task(_report_stall())
    elif path.endswith("/xff"):
        return httpx.Response(200, text=request.headers.get("x-forwarded-for", ""))
    elif path.endswith("/where"):
        prefix = request.headers.get("x-forwarded-prefix", "-")
        return httpx.Response(200, text=f"{path} {prefix}")
    elif path.endswith("/cancelled"):
        raise asyncio.CancelledError
    else:
        return httpx.Response(200, text="ok")
    return httpx.Response(200, stream=streams[-1])


def report_ports() -> None:
    real_startup = uvicorn.Server.startup

    async def startup(self, sockets=None):
        await real_startup(self, sockets)
        if self.config.lifespan == "on":
            name = "proxy"
        else:  # the admin listener has a graceful timeout, service ports don't
            name = "admin" if self.config.timeout_graceful_shutdown else "port"
        for listener in self.servers:
            for sock in listener.sockets:
                say(f"listening {name} {sock.getsockname()[1]}")

    uvicorn.Server.startup = startup


def report_signals(loop: asyncio.AbstractEventLoop) -> list:
    handlers = []
    real_add = loop.add_signal_handler

    def add_signal_handler(sig, callback, *args):
        def handled():
            callback(*args)
            say("signalled")

        handlers.append(handled)
        real_add(sig, handled)

    loop.add_signal_handler = add_signal_handler
    return handlers


async def main(home: Path) -> None:
    global rt
    app = create_app(Settings(home=home, api_key=API_KEY), None, FakeUpstream(upstream))
    rt = app.state.runtime
    report_ports()
    handlers = report_signals(asyncio.get_running_loop())
    if gate == "render":
        real_render = config_store.render

        def render(*args):
            wait_for_the_test()
            return real_render(*args)

        config_store.render = render
    elif gate == "open":
        real_open = rt.open

        async def open_(client):
            await asyncio.to_thread(wait_for_the_test)
            await real_open(client)

        rt.open = open_
    elif gate == "pending":
        real_start = HttpToolsProtocol._start_asgi_task

        def start(self, cycle, asgi):
            real_start(self, cycle, asgi)
            if cycle.scope["path"].endswith("/pending"):
                handlers[0]()  # drain
                handlers[0]()  # force, before the new task's first step

        HttpToolsProtocol._start_asgi_task = start
    await serve_listeners(app, proxy=("127.0.0.1", 0), admin=("127.0.0.1", 0))
    say(
        "result "
        + json.dumps(
            {
                "closing": rt.closing,
                # Set last thing in `Runtime.aclose`: cleanup ran to the end.
                "closed": rt.client is None,
                "in_flight": in_flight(),
                "streams_closed": [s.closed for s in streams],
                "in_flight_at_close": [
                    getattr(s, "in_flight_at_close", None) for s in streams
                ],
                "running_revision": rt.registry.revision,
            }
        )
    )


if __name__ == "__main__":
    home, gate = sys.argv[1:]
    asyncio.run(main(Path(home)))
