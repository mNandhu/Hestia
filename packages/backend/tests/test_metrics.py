import asyncio

import httpx
import pytest

from hestia.services.history import OperationRecord

from command_service import Marker, wait_for
from conftest import admin_client
from fake_upstream import FakeUpstream, Stream


async def test_counts_proxy_results(make_client, tmp_path):
    def upstream_response(request):
        if request.url.path == "/unreachable":
            raise httpx.ConnectError("connection refused")
        return httpx.Response(204)

    services = {
        "services": {
            "plain": {"upstream": "http://plain.test"},
            "broken": Marker(tmp_path).service(start_exit=1),
        }
    }
    async with make_client(FakeUpstream(upstream_response), services) as (client, app):
        assert (await client.get("/services/plain")).status_code == 204
        failed = await client.get("/services/plain/unreachable")
        assert failed.status_code == 502
        assert failed.json()["kind"] == "upstream_unreachable"
        failed = await client.get("/services/broken")
        assert failed.status_code == 503
        assert failed.json()["kind"] == "start_failed"
        assert (await client.get("/services/unknown")).status_code == 404
        async with admin_client(app) as admin:
            assert (await admin.get("/api/v1/metrics")).status_code == 401
        response = await client.get("/api/v1/metrics")

    assert response.status_code == 200
    view = response.json()
    assert view["uptime_s"] >= 0
    assert set(view["services"]) == {"plain", "broken"}
    plain = view["services"]["plain"]
    assert plain["requests_total"] == 2
    assert plain["status_classes"] == {"2xx": 1, "3xx": 0, "4xx": 0, "5xx": 1}
    assert plain["errors"] == {"upstream_unreachable": 1}
    broken = view["services"]["broken"]
    assert broken["requests_total"] == 1
    assert broken["status_classes"]["5xx"] == 1
    assert broken["errors"] == {"start_failed": 1}


async def test_counts_operations_and_forgets_removed_service(make_client, upstream):
    async with make_client(upstream) as (client, app):
        runtime = app.state.runtime
        for duration, outcome in [(1.5, "ok"), (2.5, "error"), (0.5, "cancelled")]:
            runtime.instance("ollama").reports.operation(
                OperationRecord(
                    "ollama", "start", "request", 0, duration, outcome, "stopped"
                )
            )
        for trigger in ["request", "idle", "manual", "idle"]:
            runtime.instance("ollama").reports.operation(
                OperationRecord("ollama", "stop", trigger, 0, 0.5, "ok", "stopped")
            )

        metrics = (await client.get("/api/v1/metrics")).json()["services"]["ollama"]
        assert metrics["wakes"] == {
            "count": 3,
            "ok": 1,
            "failed": 2,
            "total_duration_s": 4.5,
            "last_duration_s": 0.5,
            "max_duration_s": 2.5,
        }
        assert metrics["stops"] == {"request": 1, "idle": 2, "manual": 1}

        runtime.metrics.forget("ollama")
        assert (await client.get("/api/v1/metrics")).json()["services"] == {}


async def test_counts_midstream_error_alongside_sent_status(make_client):
    async def body():
        yield b"partial"
        raise httpx.RemoteProtocolError("upstream broke")

    stream = Stream(body())
    up = FakeUpstream(lambda r: httpx.Response(200, stream=stream))
    async with make_client(up) as (c, app):
        with pytest.raises(httpx.RemoteProtocolError):
            await c.get("/services/ollama/x")
        counters = (await c.get("/api/v1/metrics")).json()["services"]["ollama"]
        assert app.state.runtime.instance("ollama").lifecycle.in_flight == 0
    assert stream.closed
    assert counters["requests_total"] == 1
    assert counters["status_classes"] == {"2xx": 1, "3xx": 0, "4xx": 0, "5xx": 0}
    assert counters["errors"] == {"upstream_stream_error": 1}


async def test_counts_unexpected_preheader_exception_as_internal_error(make_client):
    def boom(request):
        raise RuntimeError("unexpected failure")

    async with make_client(FakeUpstream(boom)) as (c, app):
        with pytest.raises(RuntimeError, match="unexpected failure"):
            await c.get("/services/ollama/x")
        counters = (await c.get("/api/v1/metrics")).json()["services"]["ollama"]
        assert app.state.runtime.instance("ollama").lifecycle.in_flight == 0
    assert counters["requests_total"] == 1
    assert counters["status_classes"] == {"2xx": 0, "3xx": 0, "4xx": 0, "5xx": 0}
    assert counters["errors"] == {"internal_error": 1}


async def test_client_that_leaves_during_a_wake_counts_as_client_closed(
    make_client, tmp_path
):
    m = Marker(tmp_path)
    gate = tmp_path / "gate"  # never created: the start hangs
    services = {"services": {"cmd": m.service(start_gate=gate)}}
    async with make_client(FakeUpstream(), services) as (_, app):
        sent = []

        async def receive():
            await wait_for(lambda: m.starts == 1)
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/services/cmd/x",
            "raw_path": b"/services/cmd/x",
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"hestia.test")],
            "client": ("10.0.0.9", 5000),
            "server": ("hestia.test", 8080),
        }
        await asyncio.wait_for(app(scope, receive, send), 5)
        gate.touch()
        counters = app.state.runtime.metrics.snapshot()["services"]["cmd"]
    assert sent == []
    assert counters["requests_total"] == 1
    assert counters["errors"] == {"client_closed": 1}
    assert counters["status_classes"] == {"2xx": 0, "3xx": 0, "4xx": 0, "5xx": 0}


async def test_a_failing_recorder_never_breaks_the_response(make_client, caplog):
    up = FakeUpstream(lambda r: httpx.Response(204))
    async with make_client(up) as (c, app):

        def boom(*a):
            raise RuntimeError("metrics broke")

        app.state.runtime.metrics.record_request = boom
        assert (await c.get("/services/ollama/x")).status_code == 204
    assert "recording metrics for ollama failed" in caplog.text
