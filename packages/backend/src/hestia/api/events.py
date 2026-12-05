"""`GET /api/v1/events`: Server-Sent Events (D23).

Every connect starts with a full `snapshot`, then typed deltas, each with the
bus `seq` as the SSE `id`. No replay: `Last-Event-ID` is ignored and a
reconnect gets a fresh snapshot. Idle streams get a `: ping` comment every
`sse_heartbeat_s`. A consumer that falls `MAX_QUEUE` events behind gets a
final `reset` event and the stream ends (it reconnects and re-snapshots).

Hand-written rather than FastAPI's `EventSourceResponse` generator support:
the heartbeat period is a setting here, and the stream must end on `reset`.

A snapshot may already reflect changes whose `service.updated` events follow
it (the view is rendered when sent): those deltas carry full state, so
applying them again is harmless.
"""

import asyncio
import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.responses import StreamingResponse
from starlette.types import Send

from hestia.api.views import (
    ConfigChangedEvent,
    OperationFinishedEvent,
    ResetEvent,
    ServiceRemovedEvent,
    ServiceUpdatedEvent,
    SnapshotEvent,
    StreamEvent,
    config_change_view,
    operation_record_view,
    service_view,
)
from hestia.services.events import EVENTS_VERSION, Event
from hestia.services.runtime import Runtime, get_runtime

log = logging.getLogger(__name__)
router = APIRouter(tags=["events"])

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


_EVENT_NAMES = {
    "snapshot": "SnapshotEvent",
    "service.updated": "ServiceUpdatedEvent",
    "service.removed": "ServiceRemovedEvent",
    "operation.finished": "OperationFinishedEvent",
    "config.changed": "ConfigChangedEvent",
    "reset": "ResetEvent",
}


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
        services=[service_view(i) for i in rt.instances.values()],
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
    """The wire form of a bus event, or None if there is nothing to send
    (a `service.updated` for an instance that has since gone)."""
    v, seq = EVENTS_VERSION, event.seq
    match event.type:
        case "service.updated":
            inst = rt.instance(event.service_id or "")
            if inst is None:
                return None
            payload = ServiceUpdatedEvent(v=v, seq=seq, service=service_view(inst))
        case "service.removed":
            payload = ServiceRemovedEvent(
                v=v, seq=seq, service_id=event.service_id or ""
            )
        case "operation.finished":
            payload = OperationFinishedEvent(
                v=v, seq=seq, operation=operation_record_view(event.data)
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


class _EventStreamDocs(JSONResponse):
    """Only for the OpenAPI document: FastAPI documents a JSONResponse subclass
    with the schema from `responses` as is, where any other response class
    gets a stray `type: string` merged in. The endpoint returns
    `EventStreamResponse`."""

    media_type = "text/event-stream"


@router.get(
    "/events",
    summary="Stream live updates",
    response_class=_EventStreamDocs,
    responses={
        200: {
            "model": StreamEvent,
            "description": (
                "A `text/event-stream` response. Read the payload type from "
                "`event:` and the JSON payload from `data:`. When present, "
                "`id:` matches the payload's `seq`."
            ),
        }
    },
    openapi_extra={"x-sse-events": _EVENT_NAMES},
)
async def stream_events(rt: Runtime = Depends(get_runtime)):
    """Every connection starts with a `snapshot`, followed by updates. Idle streams
    send `: ping` comments. If you receive `reset`, reconnect for a fresh snapshot.
    Hestia ignores `Last-Event-ID`."""
    return EventStreamResponse(
        event_stream(rt, rt.settings.sse_heartbeat_s),
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
