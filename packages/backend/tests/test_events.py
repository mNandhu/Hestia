"""SSE unit tests: wire format, and snapshot + subscription consistency.
The generator is driven directly; real streaming is in test_events_live.py."""

import asyncio
import json

import pytest

from hestia.api import events_stream
from hestia.api.events_stream import HEARTBEAT, event_stream, format_frame
from hestia.api.views import ResetEvent
from hestia.services.driver_base import OperationError
from hestia.services.events import EVENTS_VERSION
from hestia.services.history import ConfigChangeRecord, OperationRecord
from hestia.services.registry import Registry

from conftest import SERVICES, subscribers
from fake_upstream import FakeUpstream


def parse(frame: bytes) -> dict:
    """One SSE frame -> {"id", "event", "data" (decoded JSON)} (or {"comment"})."""
    out: dict = {}
    text = frame.decode()
    assert text.endswith("\n\n"), frame
    for line in text[:-2].split("\n"):
        if line.startswith(":"):
            out["comment"] = line[2:]
            continue
        name, _, value = line.partition(": ")
        out[name] = json.loads(value) if name == "data" else value
    return out


def op(service_id="ollama", **kw) -> OperationRecord:
    defaults = dict(
        service_id=service_id,
        kind="start",
        trigger="manual",
        started_at=1000.0,
        duration_s=1.25,
        outcome="ok",
        final_state="ready",
    )
    return OperationRecord(**(defaults | kw))


def report(rt, rec: OperationRecord) -> None:
    """Record a finished operation the way the lifecycle does: through the
    current instance's report channel."""
    rt.instance(rec.service_id).reports.operation(rec)


def test_frame_is_one_data_line_with_id_and_event():
    frame = format_frame("reset", ResetEvent(v=1, reason="overflow"), seq=7)
    assert frame == b'id: 7\nevent: reset\ndata: {"v":1,"reason":"overflow"}\n\n'
    # No id for events that are not part of the sequence.
    assert not format_frame("reset", ResetEvent(v=1, reason="overflow")).startswith(
        b"id:"
    )
    assert HEARTBEAT == b": ping\n\n"


async def test_snapshot_first_tagged_with_the_bus_seq(make_client):
    async with make_client(FakeUpstream()) as (_, app):
        rt = app.state.runtime
        rt.events.publish("config.changed", None, None)  # seq moves past 0
        before = rt.events.seq
        report(rt, op())
        gen = event_stream(rt, heartbeat_s=60)
        snap = parse(await anext(gen))
        assert snap["event"] == "snapshot"
        assert snap["id"] == str(snap["data"]["seq"]) == str(before + 1)
        d = snap["data"]
        assert d["v"] == EVENTS_VERSION
        assert [s["id"] for s in d["services"]] == ["ollama", "sub"]
        assert d["operations"]["ollama"][0]["service_id"] == "ollama"
        assert d["operations"]["sub"] == []
        assert d["config_revision"] is None  # registry built from a dict
        await gen.aclose()
        assert subscribers(rt.events) == 0


async def test_snapshot_caps_history_at_ten_per_service(make_client):
    async with make_client(FakeUpstream()) as (_, app):
        rt = app.state.runtime
        for i in range(15):
            report(rt, op(started_at=float(i)))
        gen = event_stream(rt, heartbeat_s=60)
        ops = parse(await anext(gen))["data"]["operations"]["ollama"]
        assert [o["started_at"] for o in ops] == [float(i) for i in range(5, 15)]
        await gen.aclose()


async def test_events_before_connect_are_in_the_snapshot_not_replayed(make_client):
    """Snapshot + subscription are one step: nothing before it is delivered
    again, nothing after it is missed."""
    async with make_client(FakeUpstream()) as (_, app):
        rt = app.state.runtime
        report(rt, op(started_at=1.0))
        report(rt, op(started_at=2.0))
        gen = event_stream(rt, heartbeat_s=60)
        snap = parse(await anext(gen))["data"]
        assert snap["seq"] == rt.events.seq == 2
        assert len(snap["operations"]["ollama"]) == 2
        report(rt, op(started_at=3.0))
        nxt = parse(await anext(gen))
        assert nxt["event"] == "operation.finished"
        assert nxt["id"] == "3" and nxt["data"]["seq"] == 3
        assert nxt["data"]["operation"]["started_at"] == 3.0
        await gen.aclose()


async def test_delta_payloads(make_client):
    async with make_client(FakeUpstream()) as (_, app):
        rt = app.state.runtime
        gen = event_stream(rt, heartbeat_s=60)
        await anext(gen)

        rt.events.publish("service.removed", "gone")
        rt.events.publish(
            "config.changed",
            None,
            ConfigChangeRecord(
                at=5.0,
                revision_before="a",
                revision_after="b",
                added=("x",),
                changed={"ollama": ("upstream",)},
            ),
        )
        report(
            rt,
            op(
                kind="stop",
                outcome="error",
                final_state="unknown",
                error=OperationError(
                    "command_failed", "boom", exit_code=3, output_tail="secret-output"
                ),
            ),
        )
        removed, cfg, fin = [parse(await anext(gen)) for _ in range(3)]
        assert removed["event"] == "service.removed"
        assert removed["data"] == {"v": 1, "seq": 1, "service_id": "gone"}
        assert cfg["event"] == "config.changed"
        assert cfg["data"]["change"] == {
            "at": 5.0,
            "revision_before": "a",
            "revision_after": "b",
            "added": ["x"],
            "removed": [],
            "changed": {"ollama": ["upstream"]},
        }
        assert fin["event"] == "operation.finished"
        err = fin["data"]["operation"]["error"]
        assert err["kind"] == "command_failed" and err["exit_code"] == 3
        assert "secret-output" not in json.dumps(fin)  # no command output (D16)
        await gen.aclose()


async def test_service_updated_is_rendered_when_sent(make_client):
    """Rendered from the instance at send time, so several queued updates
    all show the latest state; an instance that is gone is skipped."""
    async with make_client(FakeUpstream()) as (_, app):
        rt = app.state.runtime
        gen = event_stream(rt, heartbeat_s=60)
        await anext(gen)

        lc = rt.instance("ollama").lifecycle
        rt.events.publish("service.updated", "ollama")
        # State changes after the event was queued: three requests come in.
        leases = [await lc.acquire() for _ in range(3)]
        rt.events.publish("service.updated", "vanished")
        rt.events.publish("service.removed", "vanished")
        upd = parse(await anext(gen))
        assert upd["event"] == "service.updated" and upd["id"] == "1"
        assert upd["data"]["service"]["id"] == "ollama"
        assert upd["data"]["service"]["in_flight"] == 3
        # seq 2 (vanished instance) was skipped; seq 3 follows.
        assert parse(await anext(gen))["id"] == "3"
        for lease in leases:
            lease.release()
        await gen.aclose()


async def test_heartbeat_when_idle(make_client):
    async with make_client(FakeUpstream()) as (_, app):
        gen = event_stream(app.state.runtime, heartbeat_s=0.02)
        await anext(gen)
        assert await anext(gen) == HEARTBEAT
        assert await anext(gen) == HEARTBEAT
        await gen.aclose()


async def test_overflow_sends_reset_then_ends(make_client, monkeypatch):
    async with make_client(FakeUpstream()) as (_, app):
        rt = app.state.runtime
        gen = event_stream(rt, heartbeat_s=60, max_queue=3)
        await anext(gen)
        for _ in range(5):  # the consumer is not reading
            rt.events.publish("service.updated", "ollama")
        assert subscribers(rt.events) == 0  # the bus cut it off
        reset = parse(await anext(gen))
        assert reset == {
            "event": "reset",
            "data": {"v": EVENTS_VERSION, "reason": "overflow"},
        }
        with pytest.raises(StopAsyncIteration):
            await anext(gen)


async def test_bus_close_ends_the_stream_after_queued_events(make_client):
    async with make_client(FakeUpstream()) as (_, app):
        rt = app.state.runtime
        gen = event_stream(rt, heartbeat_s=60)
        await anext(gen)
        rt.events.publish("service.removed", "x")
        rt.events.close()
        assert parse(await anext(gen))["event"] == "service.removed"
        with pytest.raises(StopAsyncIteration):
            await anext(gen)
        assert subscribers(rt.events) == 0


async def test_default_queue_limit_is_the_documented_one():
    assert events_stream.MAX_QUEUE == 256
    assert events_stream.SNAPSHOT_OPERATIONS == 10


async def test_a_client_that_stops_reading_is_cut_and_unsubscribed(
    make_client, monkeypatch
):
    monkeypatch.setattr(events_stream, "WRITE_TIMEOUT_S", 0.05)
    async with make_client(FakeUpstream()) as (_, app):
        rt = app.state.runtime
        sent = []

        async def send(message):
            sent.append(message)
            if message.get("body"):  # the snapshot write never completes
                await asyncio.Event().wait()

        response = events_stream.EventStreamResponse(event_stream(rt, 60))
        await asyncio.wait_for(response.stream_response(send), 1)
        assert [m["type"] for m in sent] == [
            "http.response.start",
            "http.response.body",
        ]
        assert subscribers(rt.events) == 0


async def test_a_failed_write_releases_the_subscription_at_once(make_client):
    async with make_client(FakeUpstream()) as (_, app):
        rt = app.state.runtime

        async def send(message):
            if message.get("body"):
                raise OSError("client went away")

        response = events_stream.EventStreamResponse(event_stream(rt, 60))
        with pytest.raises(OSError):
            await response.stream_response(send)
        assert subscribers(rt.events) == 0


async def test_shutdown_ends_streams_and_later_subscriptions(make_client):
    async with make_client(FakeUpstream()) as (_, app):
        rt = app.state.runtime
        stream = event_stream(rt, 60)
        assert parse(await anext(stream))["event"] == "snapshot"
        rt.events.close()
        assert [f async for f in stream] == []
        late = event_stream(rt, 60)
        assert parse(await anext(late))["event"] == "snapshot"
        assert [f async for f in late] == []
        assert subscribers(rt.events) == 0


async def test_a_queued_update_from_an_older_binding_is_not_rendered(make_client):
    """A lifecycle `service.updated` queued before a config edit replaced or
    rebound the instance is dropped at send time: rendered then, it would show
    the edited service before the edit's `config.changed`. The edit publishes
    its own (untagged) `service.updated` after `config.changed`, which renders
    the current instance."""
    services = {sid: dict(body) for sid, body in SERVICES["services"].items()}
    async with make_client(FakeUpstream(), {"services": services}) as (_, app):
        rt = app.state.runtime
        with rt.events.subscribe() as sub:
            # A replacement (a lifecycle field), then a rebind (a tuning field).
            for edit in ({"upstream": "http://moved.test"}, {"health_path": "/v"}):
                with await rt.instance("ollama").lifecycle.acquire():
                    pass
                queued = await asyncio.wait_for(anext(sub), 1)
                assert queued.type == "service.updated"
                assert events_stream.delta_frame(rt, queued) is not None
                services["ollama"].update(edit)
                rt.instance_set.reconfigure(
                    Registry.from_dict({"services": services}), lambda: None
                )
                assert events_stream.delta_frame(rt, queued) is None
                rt.events.publish("service.updated", "ollama")  # as an edit does
                after = await asyncio.wait_for(anext(sub), 1)
                upd = parse(events_stream.delta_frame(rt, after))
                assert upd["data"]["service"]["upstream"] == "http://moved.test"
