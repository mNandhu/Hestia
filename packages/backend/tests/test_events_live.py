"""`GET /api/v1/events` through a real uvicorn server (the management app),
the only way to see an endless stream, heartbeats and client disconnects.

The management app has no lifespan of its own: it is served (lifespan off)
inside the proxy app's lifespan, as `hestia serve` does. Proxied traffic goes
in through `make_client`'s in-process client."""

import asyncio
import contextlib
import json
import socket

import httpx
import pytest
import uvicorn

from hestia.services.history import ConfigChangeRecord, OperationRecord

from command_service import Marker, wait_for
from conftest import API_KEY
from fake_upstream import FakeUpstream

AUTH = {"Authorization": f"Bearer {API_KEY}"}
STEP = 5  # seconds any single read may take before the test fails


@contextlib.asynccontextmanager
async def serve_admin(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(
        uvicorn.Config(
            app.state.admin,
            log_config=None,
            lifespan="off",
            timeout_graceful_shutdown=1,
        )
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        # Open streams would hold uvicorn's graceful shutdown.
        app.state.runtime.events.close()
        server.should_exit = True
        await task


@pytest.fixture
async def stack(make_client):
    """(proxy client, app, runtime, admin base URL) with a cold `cmd` service."""

    @contextlib.asynccontextmanager
    async def _stack(tmp_path, up=None, **settings):
        m = Marker(tmp_path)
        services = {"services": {"cmd": m.service()}}
        async with make_client(up or FakeUpstream(), services, **settings) as (c, app):
            rt = app.state.runtime
            await wait_for(lambda: rt.instance("cmd").lifecycle.state == "cold")
            async with serve_admin(app) as base:
                yield c, app, rt, base, m

    return _stack


async def frames(response: httpx.Response):
    """Parse an SSE body into dicts: {"id", "event", "data"} or {"comment"}."""
    frame: dict = {}
    async for line in response.aiter_lines():
        if line == "":
            if frame:
                yield frame
                frame = {}
        elif line.startswith(":"):
            yield {"comment": line[1:].strip()}
        else:
            name, _, value = line.partition(": ")
            frame[name] = json.loads(value) if name == "data" else value


async def nxt(it):
    return await asyncio.wait_for(anext(it), STEP)


def connect(base, **kw):
    headers = {**AUTH, **kw.pop("headers", {})}
    client = httpx.AsyncClient(base_url=base, headers=headers, timeout=None)
    return client, client.stream("GET", "/api/v1/events", **kw)


def finished_op(service_id="cmd", **kw) -> OperationRecord:
    return OperationRecord(
        service_id=service_id,
        kind="start",
        trigger="request",
        started_at=1000.0,
        duration_s=0.5,
        outcome="ok",
        final_state="ready",
        **kw,
    )


async def test_headers_and_snapshot_first(stack, tmp_path):
    async with stack(tmp_path) as (_, _, rt, base, _m):
        seq0 = rt.events.seq
        client, stream = connect(base)
        async with client, stream as r:
            assert r.status_code == 200
            assert r.headers["content-type"].startswith("text/event-stream")
            assert r.headers["cache-control"] == "no-cache"
            assert r.headers["x-accel-buffering"] == "no"
            it = frames(r)
            snap = await nxt(it)
            assert snap["event"] == "snapshot"
            assert snap["id"] == str(snap["data"]["seq"]) == str(seq0)
            svc = {s["id"]: s for s in snap["data"]["services"]}
            assert svc["cmd"]["state"] == "cold"
            assert snap["data"]["operations"] == {"cmd": []}
            assert rt.events.subscriber_count == 1


async def test_proxied_request_streams_service_updates(stack, tmp_path):
    async with stack(tmp_path) as (c, _, rt, base, m):
        client, stream = connect(base)
        async with client, stream as r:
            it = frames(r)
            snap = await nxt(it)
            woke = asyncio.create_task(c.get("/services/cmd/x"))
            seen, ops = [], []
            # Until the wake has finished and the request's lease is released.
            while not (
                ops
                and seen
                and seen[-1]["data"]["service"]["state"] == "ready"
                and seen[-1]["data"]["service"]["in_flight"] == 0
            ):
                f = await nxt(it)
                (ops if f["event"] == "operation.finished" else seen).append(f)
            assert (await woke).status_code == 200
            assert all(f["event"] == "service.updated" for f in seen)
            # The wake itself is reported once, as a request-triggered start.
            [op] = ops
            assert op["data"]["operation"]["service_id"] == "cmd"
            assert op["data"]["operation"]["kind"] == "start"
            assert op["data"]["operation"]["trigger"] == "request"
            assert op["data"]["operation"]["outcome"] == "ok"
            seqs = sorted(f["data"]["seq"] for f in seen + ops)
            assert seqs == sorted(set(seqs)) and seqs[0] > snap["data"]["seq"]
            assert [f["id"] for f in seen] == [str(f["data"]["seq"]) for f in seen]
            states = {f["data"]["service"]["state"] for f in seen}
            assert "starting" in states or "ready" in states
            assert m.starts == 1


async def test_operation_finished_and_config_changed(stack, tmp_path):
    async with stack(tmp_path) as (_, _, rt, base, _m):
        client, stream = connect(base)
        async with client, stream as r:
            it = frames(r)
            await nxt(it)
            rt.instance("cmd").reports.operation(finished_op())
            rt.events.publish(
                "config.changed",
                None,
                ConfigChangeRecord(at=1.0, revision_before=None, revision_after="r1"),
            )
            rt.events.publish("service.removed", "old")
            op, cfg, removed = await nxt(it), await nxt(it), await nxt(it)
            assert op["event"] == "operation.finished"
            assert op["data"]["operation"]["service_id"] == "cmd"
            assert op["data"]["operation"]["outcome"] == "ok"
            assert cfg["event"] == "config.changed"
            assert cfg["data"]["change"]["revision_after"] == "r1"
            assert removed["event"] == "service.removed"
            assert removed["data"]["service_id"] == "old"
            assert [int(f["id"]) for f in (op, cfg, removed)] == sorted(
                int(f["id"]) for f in (op, cfg, removed)
            )


async def test_heartbeat(stack, tmp_path):
    async with stack(tmp_path, sse_heartbeat_s=0.05) as (_, _, _rt, base, _m):
        client, stream = connect(base)
        async with client, stream as r:
            it = frames(r)
            await nxt(it)
            assert await nxt(it) == {"comment": "ping"}
            assert await nxt(it) == {"comment": "ping"}


async def test_reconnect_gets_a_fresh_snapshot_even_with_last_event_id(stack, tmp_path):
    async with stack(tmp_path) as (_, _, rt, base, _m):
        client, stream = connect(base)
        async with client, stream as r:
            it = frames(r)
            first = await nxt(it)
            rt.instance("cmd").reports.operation(finished_op())
            seen = await nxt(it)
            assert seen["event"] == "operation.finished"
        await wait_for(lambda: rt.events.subscriber_count == 0)

        # While disconnected another event happens, then the client returns
        # with the Last-Event-ID the browser would send.
        rt.instance("cmd").reports.operation(finished_op())
        client, stream = connect(base, headers={"Last-Event-ID": seen["id"]})
        async with client, stream as r:
            it = frames(r)
            snap = await nxt(it)
            assert snap["event"] == "snapshot"  # not a replay of anything
            assert snap["data"]["seq"] == rt.events.seq > int(seen["id"])
            assert len(snap["data"]["operations"]["cmd"]) == 2
            assert snap["data"]["seq"] > first["data"]["seq"]


async def test_overflow_sends_reset_and_closes(stack, tmp_path):
    async with stack(tmp_path) as (_, _, rt, base, _m):
        client, stream = connect(base)
        async with client, stream as r:
            it = frames(r)
            await nxt(it)
            await wait_for(lambda: rt.events.subscriber_count == 1)
            # Synchronous, so the server task can't drain between publishes:
            # the same as a consumer that stopped reading.
            for _ in range(300):
                rt.events.publish("service.updated", "cmd")
            assert rt.events.subscriber_count == 0
            reset = await nxt(it)
            assert reset["event"] == "reset"
            assert reset["data"]["reason"] == "overflow"
            assert "id" not in reset
            with pytest.raises(StopAsyncIteration):  # the server ended the stream
                await nxt(it)


async def test_client_disconnect_unsubscribes(stack, tmp_path):
    async with stack(tmp_path) as (_, _, rt, base, _m):
        assert rt.events.subscriber_count == 0
        client, stream = connect(base)
        async with client:
            async with stream as r:
                it = frames(r)
                await nxt(it)
                assert rt.events.subscriber_count == 1
            # The context exit closed the connection mid-stream.
            await wait_for(lambda: rt.events.subscriber_count == 0)

        # Same when nothing was ever read after the snapshot and the client
        # vanishes while the server is idle (several at once).
        clients = [httpx.AsyncClient(base_url=base, headers=AUTH) for _ in range(3)]
        for cl in clients:
            req = cl.build_request("GET", "/api/v1/events")
            await cl.send(req, stream=True)
        await wait_for(lambda: rt.events.subscriber_count == 3)
        for cl in clients:
            await cl.aclose()
        await wait_for(lambda: rt.events.subscriber_count == 0)


async def test_shutdown_ends_the_stream_cleanly(stack, tmp_path):
    async with stack(tmp_path) as (_, _, rt, base, _m):
        client, stream = connect(base)
        async with client, stream as r:
            it = frames(r)
            await nxt(it)
            rt.instance("cmd").reports.operation(finished_op())
            rt.events.close()  # what Runtime.aclose does
            assert (await nxt(it))["event"] == "operation.finished"
            with pytest.raises(StopAsyncIteration):
                await nxt(it)
            assert rt.events.subscriber_count == 0


async def test_requires_the_api_key(stack, tmp_path):
    async with stack(tmp_path) as (_, _, rt, base, _m):
        async with httpx.AsyncClient(base_url=base, timeout=STEP) as c:
            none = await c.get("/api/v1/events")
            wrong = await c.get(
                "/api/v1/events", headers={"Authorization": "Bearer nope"}
            )
        for r in (none, wrong):
            assert r.status_code == 401
            assert r.json()["kind"] == "unauthorized"
        assert rt.events.subscriber_count == 0


async def test_openapi_documents_the_payloads(make_client):
    async with make_client(FakeUpstream()) as (_, app):
        doc = app.state.admin.openapi()
        op = doc["paths"]["/api/v1/events"]["get"]
        assert op["operationId"] == "stream_events"
        schema = op["responses"]["200"]["content"]["text/event-stream"]["schema"]
        assert "type" not in schema  # just the anyOf of payload schemas
        assert len(schema["anyOf"]) == len(op["x-sse-events"])
        schemas = doc["components"]["schemas"]
        for name in op["x-sse-events"].values():
            assert name in schemas
