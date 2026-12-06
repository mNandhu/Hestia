"""Map the management events stream to HTTP and OpenAPI (D23)."""

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from hestia.api.events_stream import EventStreamResponse, event_stream
from hestia.api.views import StreamEvent
from hestia.services.runtime import Runtime, get_runtime

router = APIRouter(tags=["events"])

_EVENT_NAMES = {
    "snapshot": "SnapshotEvent",
    "service.updated": "ServiceUpdatedEvent",
    "service.removed": "ServiceRemovedEvent",
    "operation.finished": "OperationFinishedEvent",
    "action.finished": "ActionFinishedEvent",
    "config.changed": "ConfigChangedEvent",
    "reset": "ResetEvent",
}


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
