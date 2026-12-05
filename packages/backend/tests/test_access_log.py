import asyncio
import logging

import httpx
import pytest
from test_streaming_live import serve as serve

from hestia.core.access_log import AccessLog

from command_service import wait_for
from fake_upstream import FakeUpstream, Stream

LOGGER = "hestia.access"


def access_lines(caplog):
    return [record.getMessage() for record in caplog.records if record.name == LOGGER]


async def test_logs_both_listeners_without_queries(make_client, caplog):
    caplog.set_level(logging.INFO, logger=LOGGER)
    upstream = FakeUpstream(lambda r: httpx.Response(200, content=b"ok"))
    async with make_client(upstream) as (client, _):
        await client.get("/services/ollama/chat?token=proxy-secret")
        await client.get("/api/v1/metrics?token=admin-secret")

    proxy, admin = access_lines(caplog)
    assert "listener=proxy client_ip=10.0.0.7 method=GET" in proxy
    assert "path='/services/ollama/chat' status=200 response_bytes=2" in proxy
    assert "duration_ms=" in proxy and "service_id='ollama' outcome=finished" in proxy
    assert "listener=admin client_ip=10.0.0.7 method=GET" in admin
    assert "path='/api/v1/metrics' status=200" in admin
    assert "service_id=None outcome=finished" in admin
    assert all("token" not in line and "secret" not in line for line in (proxy, admin))


@pytest.mark.parametrize("disconnect", [False, True])
async def test_logs_stream_at_termination(serve, caplog, disconnect):
    caplog.set_level(logging.INFO, logger=LOGGER)
    gate = asyncio.Event()

    async def body():
        yield b"first"
        await gate.wait()
        yield b"second"

    base, _ = await serve(
        FakeUpstream(lambda r: httpx.Response(200, stream=Stream(body())))
    )
    async with httpx.AsyncClient(base_url=base, timeout=5) as client:
        async with client.stream("GET", "/services/ollama/chat") as response:
            chunks = response.aiter_raw()
            assert await asyncio.wait_for(anext(chunks), timeout=2) == b"first"
            assert not access_lines(caplog)
            if not disconnect:
                gate.set()
                assert b"".join([chunk async for chunk in chunks]) == b"second"

    await wait_for(lambda: bool(access_lines(caplog)))
    (line,) = access_lines(caplog)
    if disconnect:
        assert "status=200 response_bytes=5" in line
        assert "outcome=disconnected" in line
    else:
        assert "status=200 response_bytes=11" in line
        assert "outcome=finished" in line


@pytest.mark.parametrize("error", [False, True])
async def test_logs_zero_status_without_response(caplog, error):
    caplog.set_level(logging.INFO, logger=LOGGER)
    failure = RuntimeError("unexpected")

    async def app(scope, receive, send):
        if error:
            raise failure
        assert await receive() == {"type": "http.disconnect"}

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        pytest.fail("response started unexpectedly")

    middleware = AccessLog(app, "proxy")
    scope = {"type": "http", "path": "/services/ollama", "method": "GET"}
    if error:
        with pytest.raises(RuntimeError) as exc:
            await middleware(scope, receive, send)
        assert exc.value is failure
    else:
        await middleware(scope, receive, send)
    (line,) = access_lines(caplog)
    assert "status=0 response_bytes=0" in line
    assert f"outcome={'error' if error else 'disconnected'}" in line


@pytest.mark.parametrize(
    ("failure", "outcome"),
    [(RuntimeError("mid-stream"), "error"), (asyncio.CancelledError(), "cancelled")],
)
async def test_keeps_the_sent_status_when_a_stream_fails(caplog, failure, outcome):
    caplog.set_level(logging.INFO, logger=LOGGER)

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"abc", "more_body": True})
        raise failure

    async def send(message):
        pass

    scope = {"type": "http", "path": "/services/ollama", "method": "GET"}
    with pytest.raises(type(failure)):
        await AccessLog(app, "proxy")(scope, None, send)
    (line,) = access_lines(caplog)
    assert "status=200 response_bytes=3" in line
    assert f"outcome={outcome}" in line


async def test_query_strings_never_reach_any_log(make_client, caplog):
    caplog.set_level(logging.DEBUG)
    up = FakeUpstream(lambda r: httpx.Response(200))
    async with make_client(up) as (c, _):
        caplog.set_level(logging.DEBUG)  # create_app ran setup_logging
        r = await c.get("/services/ollama/x?token=s3cret-value")
        assert r.status_code == 200
    assert up.requests and "s3cret-value" in str(up.requests[0].url)
    assert "s3cret-value" not in caplog.text
    assert all("s3cret-value" not in r.getMessage() for r in caplog.records)
