"""`hestia serve`'s two listeners through real uvicorn: how signals stop them.

Each test runs `serve_listeners` in a child process (`serve_child.py`), so the
signals sent reach that process and never pytest. The child binds port 0 and
reports the ports it got, so no port is free between choosing and binding."""

import asyncio
import contextlib
import json
import os
import signal
import socket
import sys
from pathlib import Path

import httpx
import pytest
import yaml

from hestia.services.registry import config_revision

API_KEY = "test-key"
CHILD = Path(__file__).with_name("serve_child.py")
PLAIN = {"upstream": "http://plain.test", "health_path": None, "readiness": "tcp"}
DEADLINE_S = 15


def refuses(port: int) -> bool:
    """A new connection to `port` is refused: nothing listens there."""
    with socket.socket() as s:
        try:
            s.connect(("127.0.0.1", port))
        except ConnectionRefusedError:
            return True
        except ConnectionResetError:
            # Accepted into the backlog just as the listener closed: not yet.
            return False
    return False


class Child:
    def __init__(self, tmp_path: Path, proc: asyncio.subprocess.Process):
        self.tmp_path = tmp_path
        self.proc = proc
        self.ports: dict[str, int] = {}
        self.lines: list[str] = []

    async def line(self, timeout: float = DEADLINE_S) -> str:
        raw = await asyncio.wait_for(self.proc.stdout.readline(), timeout)
        if not raw:
            raise AssertionError(f"the child exited:\n{self.stderr()}")
        return self._record(raw.decode().rstrip("\n"))

    def _record(self, line: str) -> str:
        self.lines.append(line)
        if line.startswith("listening "):
            _, name, port = line.split()
            self.ports[name] = int(port)
        return line

    async def seen(self, line: str, count: int = 1) -> None:
        """Reads on until the child has printed `line` `count` times."""
        while self.lines.count(line) < count:
            await self.line()

    async def gate_entered(self) -> None:
        await self.seen("gate")

    async def release_gate(self) -> None:
        self.proc.stdin.write(b"go\n")
        await self.proc.stdin.drain()

    async def signal(self) -> None:
        """Sends SIGTERM and waits until the child has handled it."""
        count = self.lines.count("signalled") + 1
        self.proc.send_signal(signal.SIGTERM)
        await self.seen("signalled", count)

    async def exits(self, *, tracebacks: bool = False) -> dict:
        """Waits for the child to exit cleanly; its `result` line."""
        try:
            out, _ = await asyncio.wait_for(self.proc.communicate(), DEADLINE_S)
        except TimeoutError:
            raise AssertionError(f"the child never exited:\n{self.stderr()}") from None
        for line in out.decode().splitlines():
            self._record(line)
        assert self.proc.returncode == 0, self.stderr()
        if not tracebacks:
            # Nothing logged as an error, forced shutdown included.
            assert "Traceback" not in self.stderr(), self.stderr()
            assert " ERROR " not in self.stderr(), self.stderr()
        [result] = [ln for ln in self.lines if ln.startswith("result ")]
        return json.loads(result.removeprefix("result "))

    def stderr(self) -> str:
        return (self.tmp_path / "stderr.log").read_text()

    @property
    def proxy_port(self) -> int:
        return self.ports["proxy"]

    @property
    def admin_port(self) -> int:
        return self.ports["admin"]

    def admin(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{self.admin_port}",
            headers={"Authorization": f"Bearer {API_KEY}"},
            timeout=DEADLINE_S,
        )

    def proxy(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{self.proxy_port}", timeout=DEADLINE_S
        )

    async def up(self) -> None:
        """Both listeners are bound (the admin one starts last) and answer."""
        while "admin" not in self.ports:
            await self.line()
        async with self.admin() as c, self.proxy() as p:
            await c.get("/api/v1/config")
            await p.get("/health")

    async def draining(self) -> None:
        """The first signal was handled: neither listener takes connections."""
        await self.signal()
        assert refuses(self.admin_port) and refuses(self.proxy_port)


@contextlib.asynccontextmanager
async def serving(tmp_path: Path, gate: str, plain: dict = PLAIN):
    (tmp_path / "hestia.yml").write_text(yaml.safe_dump({"services": {"plain": plain}}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("HESTIA_")}
    with (tmp_path / "stderr.log").open("wb") as stderr:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            str(CHILD),
            str(tmp_path),
            gate,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=stderr,
            cwd=tmp_path,  # no .env of the checkout
            env=env,
        )
    try:
        yield Child(tmp_path, proc)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


@contextlib.contextmanager
def raw_request(port: int, path: str, *, rcvbuf: int | None = None):
    """A GET on a plain socket, which the test can then stop reading."""
    with socket.socket() as s:
        if rcvbuf is not None:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        s.settimeout(DEADLINE_S)
        s.connect(("127.0.0.1", port))
        s.sendall(f"GET {path} HTTP/1.1\r\nHost: hestia\r\n\r\n".encode())
        yield s


async def test_one_signal_lets_a_config_write_in_progress_finish(tmp_path):
    async with serving(tmp_path, "render") as child:
        await child.up()
        async with child.admin() as c:
            revision = (await c.get("/api/v1/config")).json()["revision"]
            put = asyncio.create_task(
                c.put(
                    "/api/v1/config/services/plain",
                    json={**PLAIN, "upstream": "http://new.test"},
                    headers={"If-Match": f'"{revision}"'},
                )
            )
            await child.gate_entered()
            await child.draining()
            # The runtime stays up until the management drain is done.
            assert child.proc.returncode is None
            await child.release_gate()
            r = await put
        result = await child.exits()
    # Written and loaded, never one without the other.
    assert r.status_code == 200, r.text
    path = tmp_path / "hestia.yml"
    assert result["running_revision"] == config_revision(path.read_bytes())
    assert yaml.safe_load(path.read_text())["services"]["plain"]["upstream"] == (
        "http://new.test"
    )
    assert result["closing"] and result["closed"]


async def test_a_second_signal_ends_everything_in_flight(tmp_path):
    before = None
    async with serving(tmp_path, "render") as child:
        await child.up()
        before = (tmp_path / "hestia.yml").read_bytes()
        async with child.admin() as c, child.proxy() as p:
            # A proxied stream that never ends on its own.
            async with p.stream("GET", "/services/plain/stream") as stream:
                chunks = stream.aiter_raw()
                assert await anext(chunks) == b"first\n"
                revision = (await c.get("/api/v1/config")).json()["revision"]
                put = asyncio.create_task(
                    c.put(
                        "/api/v1/config/services/plain",
                        json={**PLAIN, "upstream": "http://new.test"},
                        headers={"If-Match": f'"{revision}"'},
                    )
                )
                await child.gate_entered()
                await child.draining()
                await child.signal()
                result = await child.exits()
                # The stream was ended, not left to hang.
                with contextlib.suppress(httpx.HTTPError):
                    async for _ in chunks:
                        pass
            outcome = await asyncio.gather(put, return_exceptions=True)
    # The held write was refused or cut off, never committed.
    [r] = outcome
    assert not (isinstance(r, httpx.Response) and r.status_code == 200), r.text
    assert (tmp_path / "hestia.yml").read_bytes() == before
    assert not list(tmp_path.glob(".*.tmp"))
    # Cleanup ran: writes refused, the runtime closed, the lease released and
    # the upstream response closed.
    assert result["closing"] and result["closed"]
    assert result["in_flight"] == 0
    assert result["streams_closed"] == [True]


async def test_a_second_signal_does_not_wait_on_a_client_that_stopped_reading(
    tmp_path,
):
    async with serving(tmp_path, "none") as child:
        await child.up()
        with raw_request(child.proxy_port, "/services/plain/flood", rcvbuf=4096) as s:
            assert s.recv(1024).startswith(b"HTTP/1.1 200")
            # Socket buffers and uvicorn's write buffer are full; the client
            # reads nothing more.
            await child.seen("stalled")
            await child.draining()
            await child.signal()
            result = await child.exits()
    assert result["closing"] and result["closed"]
    assert result["in_flight"] == 0
    assert result["streams_closed"] == [True]


async def test_a_second_signal_drops_a_request_whose_task_has_not_run(tmp_path):
    # Both signals arrive between uvicorn creating the request's task and
    # that task's first step (see serve_child.py).
    async with serving(tmp_path, "pending") as child:
        await child.up()
        with raw_request(child.proxy_port, "/services/plain/pending"):
            await child.seen("signalled", 2)
            result = await child.exits()
    assert result["closing"] and result["closed"]
    assert result["in_flight"] == 0


async def more_signals_while_the_upstream_closes(child: Child) -> None:
    await child.draining()
    await child.signal()
    await child.gate_entered()  # the upstream is closing...
    await child.signal()  # ...and a third signal arrives, and a fourth
    await child.signal()


@pytest.mark.parametrize("backpressured", [False, True])
async def test_more_signals_never_cut_an_upstream_close_short(tmp_path, backpressured):
    async with serving(tmp_path, "close") as child:
        await child.up()
        if backpressured:
            # Cancelled while sending: the relay may never resume, so the
            # request's own `finally` closes the upstream.
            path = "/services/plain/held-flood"
            with raw_request(child.proxy_port, path, rcvbuf=4096) as s:
                assert s.recv(1024).startswith(b"HTTP/1.1 200")
                await child.seen("stalled")
                await more_signals_while_the_upstream_closes(child)
            # The client is gone too, so only the held close can keep the
            # child from reporting.
        else:
            # Waiting on the upstream: the relay's `finally` closes it.
            async with child.proxy() as p:
                async with p.stream("GET", "/services/plain/held") as stream:
                    assert await anext(stream.aiter_raw()) == b"first\n"
                    await more_signals_while_the_upstream_closes(child)
        await child.release_gate()
        result = await child.exits()
    # The close ran to the end, and only then was the lease released.
    assert result["streams_closed"] == [True]
    assert result["in_flight_at_close"] == [1]
    assert result["in_flight"] == 0
    assert result["closing"] and result["closed"]


async def test_a_cancelled_request_before_any_signal_is_still_logged(tmp_path):
    async with serving(tmp_path, "none") as child:
        await child.up()
        async with child.proxy() as p:
            r = await p.get("/services/plain/cancelled")
        assert r.status_code == 500
        await child.signal()
        await child.exits(tracebacks=True)
    assert "Exception in ASGI application" in child.stderr()
    assert "CancelledError" in child.stderr()


async def test_the_proxy_listener_ignores_forwarding_headers_from_loopback(tmp_path):
    """uvicorn would trust them from 127.0.0.1 (FORWARDED_ALLOW_IPS) and rewrite
    the client address; the proxy listener must keep the real peer."""
    async with serving(tmp_path, "none") as child:
        await child.up()
        async with child.proxy() as p:
            r = await p.get(
                "/services/plain/xff", headers={"X-Forwarded-For": "9.9.9.9"}
            )
        await child.signal()
        await child.exits()
    assert r.text == "127.0.0.1"
    assert "client_ip=127.0.0.1" in child.stderr()
    assert "9.9.9.9" not in child.stderr()


async def test_a_signal_during_startup_stops_cleanly(tmp_path):
    async with serving(tmp_path, "open") as child:
        await child.gate_entered()  # the proxy's lifespan is starting
        await child.signal()
        await child.release_gate()
        result = await child.exits()
    # The management listener never opened; the proxy's is closed again.
    assert "admin" not in child.ports
    assert refuses(child.proxy_port)
    assert result["closing"] and result["closed"]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_a_service_port_serves_it_at_the_root_and_follows_edits(tmp_path):
    port, moved = free_port(), free_port()
    async with serving(tmp_path, "", {**PLAIN, "port": port}) as child:
        await child.up()
        await child.seen(f"listening port {port}")
        async with httpx.AsyncClient(timeout=DEADLINE_S) as c:
            r = await c.get(f"http://127.0.0.1:{port}/a/where")
            assert r.text == "/a/where -"  # at the root: no prefix
            r = await c.get(
                f"http://127.0.0.1:{child.proxy_port}/services/plain/a/where"
            )
            assert r.text == "/a/where /services/plain"  # the shared path still works
            async with child.admin() as admin:
                revision = (await admin.get("/api/v1/config")).json()["revision"]
                r = await admin.put(
                    "/api/v1/config/services/plain",
                    json={**PLAIN, "port": moved},
                    headers={"If-Match": f'"{revision}"'},
                )
                assert r.status_code == 200, r.text
            await child.seen(f"listening port {moved}")
            assert (await c.get(f"http://127.0.0.1:{moved}/where")).text == "/where -"
            for _ in range(100):
                if refuses(port):
                    break
                await asyncio.sleep(0.05)
            assert refuses(port)
        await child.signal()
        result = await child.exits()
    assert result["closed"]
    assert refuses(moved)


async def until_refused(port: int) -> None:
    for _ in range(100):
        if refuses(port):
            return
        await asyncio.sleep(0.05)
    assert refuses(port)


async def put_plain(child: Child, body: dict) -> None:
    async with child.admin() as admin:
        revision = (await admin.get("/api/v1/config")).json()["revision"]
        r = await admin.put(
            "/api/v1/config/services/plain",
            json=body,
            headers={"If-Match": f'"{revision}"'},
        )
        assert r.status_code == 200, r.text


def first_chunk(s: socket.socket) -> None:
    data = b""
    while b"first" not in data:
        data += s.recv(4096)


async def test_a_removed_port_drains_and_shutdown_still_ends_it(tmp_path):
    port = free_port()
    async with serving(tmp_path, "", {**PLAIN, "port": port}) as child:
        await child.up()
        await child.seen(f"listening port {port}")
        with raw_request(port, "/stream") as s:
            first_chunk(s)
            await put_plain(child, PLAIN)  # the port is gone
            await until_refused(port)
            await child.signal()
            await asyncio.sleep(0.5)
            assert child.proc.returncode is None  # its stream keeps it draining
            await child.signal()  # forced
            result = await child.exits()
    assert result["closed"] and result["in_flight"] == 0
    assert all(result["streams_closed"])


async def test_signals_drain_then_force_a_service_port(tmp_path):
    port = free_port()
    async with serving(tmp_path, "", {**PLAIN, "port": port}) as child:
        await child.up()
        await child.seen(f"listening port {port}")
        with raw_request(port, "/stream") as s:
            first_chunk(s)
            await child.draining()
            assert refuses(port)
            await asyncio.sleep(0.5)
            assert child.proc.returncode is None
            await child.signal()
            result = await child.exits()
    assert result["closed"] and result["in_flight"] == 0


async def test_a_port_removed_and_added_back_at_once_opens_again(tmp_path):
    port = free_port()
    async with serving(tmp_path, "", {**PLAIN, "port": port}) as child:
        await child.up()
        await child.seen(f"listening port {port}")
        await put_plain(child, PLAIN)
        await put_plain(child, {**PLAIN, "port": port})  # before uvicorn's next tick
        await child.seen(f"listening port {port}", 2)
        async with httpx.AsyncClient(timeout=DEADLINE_S) as c:
            assert (await c.get(f"http://127.0.0.1:{port}/where")).text == "/where -"
        await child.signal()
        await child.exits()
