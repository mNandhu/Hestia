"""`GET /api/v1/events` wire format: Server-Sent Events (D23). Lives in `api/`
because it renders views; the router (`events.py`) only maps the route.

Every connect starts with a full `snapshot`, then typed deltas, each with the
bus `seq` as the SSE `id`. No replay: `Last-Event-ID` is ignored and a
reconnect gets a fresh snapshot. Idle streams get a `: ping` comment every
`sse_heartbeat_s`. A consumer that falls `MAX_QUEUE` events behind gets a
final `reset` event and the stream ends (it reconnects and re-snapshots).

Hand-written rather than FastAPI's `EventSourceResponse` generator support:
the heartbeat period is a setting here, and the stream must end on `reset`.

A snapshot may already reflect changes whose `service.updated` events follow
it (the view is rendered when sent): those deltas carry full state, so
applying them again is harmless. A lifecycle update queued before a config
edit replaced or rebound its instance is not sent (`delta_frame`), so no
view of the edited service comes before the edit's `config.changed`.
"""

import asyncio
import logging
from collections.abc import AsyncIterator

from pydantic import BaseModel
from starlette.responses import StreamingResponse
from starlette.types import Send

from hestia.api.views import (
    ActionFinishedEvent,
    ConfigChangedEvent,
    OperationFinishedEvent,
    ResetEvent,
    ServiceRemovedEvent,
    ServiceUpdatedEvent,
    SnapshotEvent,
    action_record_view,
    config_change_view,
    operation_record_view,
    service_view,
)
from hestia.services.events import EVENTS_VERSION, Event
from hestia.services.runtime import Runtime

log = logging.getLogger(__name__)

# Recent operations per service in the snapshot.
SNAPSHOT_OPERATIONS = 10
# Events a subscriber may be behind before it is cut off.
MAX_QUEUE = 256

HEARTBEAT = b": ping\n\n"
# A single write to the client may take this long before the stream is cut.
WRITE_TIMEOUT_S = 10.0


class EventStreamResponse(StreamingResponse):
    """A `text/event-stream` body. (Not FastAPI's `EventSourceResponse`: on a
    route it makes FastAPI drive the endpoint as a generator and add its own
    fixed-interval keepalive.)"""

    media_type = "text/event-stream"

    async def stream_response(self, send: Send) -> None:
        """Like Starlette's, plus: each write must finish within
        `WRITE_TIMEOUT_S` (a client that stopped reading would otherwise hold
        the response, and shutdown, forever), and the body generator is
        closed however the stream ends, so its subscription is released now
        rather than at garbage collection."""
        body = self.body_iterator

        async def write(chunk: bytes, more: bool = True) -> None:
            message = {"type": "http.response.body", "body": chunk, "more_body": more}
            await asyncio.wait_for(send(message), WRITE_TIMEOUT_S)

        try:
            start = {
                "type": "http.response.start",
                "status": self.status_code,
                "headers": self.raw_headers,
            }
            await asyncio.wait_for(send(start), WRITE_TIMEOUT_S)
            async for chunk in body:
                await write(chunk)
            await write(b"", more=False)
        except TimeoutError:
            log.info("event stream client stopped reading; closing it")
        finally:
            if hasattr(body, "aclose"):
                await body.aclose()


def format_frame(event: str, payload: BaseModel, seq: int | None = None) -> bytes:
    """One SSE frame. The JSON is a single line, so one `data:` field is enough."""
    head = f"id: {seq}\n" if seq is not None else ""
    return f"{head}event: {event}\ndata: {payload.model_dump_json()}\n\n".encode()


def snapshot_frame(rt: Runtime, seq: int) -> bytes:
    """Synchronous on purpose: the caller must subscribe and call this with no
    `await` between (the bus's consistency rule)."""
    payload = SnapshotEvent(
        v=EVENTS_VERSION,
        seq=seq,
        services=[service_view(i, rt.history) for i in rt.instances.values()],
        operations={
            sid: [
                operation_record_view(r)
                for r in rt.history.operations(sid)[-SNAPSHOT_OPERATIONS:]
            ]
            for sid in rt.instances
        },
        config_revision=rt.registry.revision,
    )
    return format_frame("snapshot", payload, seq)


def delta_frame(rt: Runtime, event: Event) -> bytes | None:
    """The wire form of a bus event, or None if there is nothing to send:
    a `service.updated` for an instance that has since gone, or one its
    lifecycle published under a definition a config edit has since replaced
    (the edit sends its own after `config.changed`; rendering this one now
    would show the edited service first)."""
    v, seq = EVENTS_VERSION, event.seq
    match event.type:
        case "service.updated":
            inst = rt.instance(event.service_id or "")
            if inst is None:
                return None
            if event.binding is not None and event.binding is not inst.binding:
                return None
            payload = ServiceUpdatedEvent(
                v=v, seq=seq, service=service_view(inst, rt.history)
            )
        case "service.removed":
            payload = ServiceRemovedEvent(
                v=v, seq=seq, service_id=event.service_id or ""
            )
        case "operation.finished":
            payload = OperationFinishedEvent(
                v=v, seq=seq, operation=operation_record_view(event.data)
            )
        case "action.finished":
            payload = ActionFinishedEvent(
                v=v, seq=seq, action=action_record_view(event.data)
            )
        case "config.changed":
            payload = ConfigChangedEvent(
                v=v, seq=seq, change=config_change_view(event.data)
            )
        case _:
            return None
    return format_frame(event.type, payload, seq)


async def event_stream(
    rt: Runtime, heartbeat_s: float, max_queue: int = MAX_QUEUE
) -> AsyncIterator[bytes]:
    # The subscription closes (and the bus forgets it) however this generator
    # ends: normal end, client disconnect (cancellation) or an error.
    with rt.events.subscribe(max_queue=max_queue) as sub:
        # No `await` between subscribing and the snapshot (D23 consistency rule).
        first = snapshot_frame(rt, sub.after_seq)
        yield first
        while True:
            try:
                event = await asyncio.wait_for(anext(sub), heartbeat_s)
            except TimeoutError:
                yield HEARTBEAT
                continue
            except StopAsyncIteration:
                break
            frame = delta_frame(rt, event)
            if frame is not None:
                yield frame
        if sub.close_reason == "overflow":
            yield format_frame("reset", ResetEvent(v=EVENTS_VERSION, reason="overflow"))
