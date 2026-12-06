"""Event bus: domain changes, numbered, fanned out to subscribers (D23).

The bus only carries *what* changed; `GET /api/v1/events` turns each event into
its wire form when it sends it (e.g. renders the service's current view for
`service.updated`), so a coalesced change always shows the latest state.

Consistency rule: take a snapshot and subscribe in the same synchronous step
(no `await` between them). The subscription then gets exactly the events after
`bus.seq` at that moment, and the snapshot is tagged with that `seq`.

A subscriber that falls `max_queue` events behind is closed (reason
`overflow`); its client reconnects and gets a fresh snapshot. No replay.
"""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Literal

from hestia.services.driver_base import OperationError
from hestia.services.history import ConfigChangeRecord, OperationRecord

# Version of the event payload schema; bump on incompatible wire changes.
EVENTS_VERSION = 1

EventType = Literal[
    # A service's lifecycle state, counters or operation changed (`service_id`).
    "service.updated",
    # A service left the registry (`service_id`); its instance was relinquished.
    "service.removed",
    # The config was rewritten; `data` is a `ConfigChangeRecord`.
    "config.changed",
    # A start or stop finished; `data` is an `OperationRecord`.
    "operation.finished",
    # A control action finished; `data` is an `ActionRecord`.
    "action.finished",
]

ControlAction = Literal["start", "stop", "restart"]


@dataclass(frozen=True)
class ActionRecord:
    """How a control action (one start/stop/restart call) ended, keyed by the
    `action_id` its response carried. Not history and not metrics: those count
    operations, and an action may run none (D23)."""

    action_id: str
    service_id: str
    action: ControlAction
    ok: bool
    error: OperationError | None = None
    # A LifecycleErrorKind when the lifecycle refused the action (e.g. a
    # restart's start finding the service `unknown`).
    refused: str | None = None


# `config.changed` carries a ConfigChangeRecord, `operation.finished` an
# OperationRecord, `action.finished` an ActionRecord, the others nothing.
EventData = OperationRecord | ConfigChangeRecord | ActionRecord | None

CloseReason = Literal["overflow", "closed"]


@dataclass(frozen=True)
class Event:
    seq: int
    type: EventType
    service_id: str | None = None
    data: EventData = None
    # For a `service.updated` from an instance's own lifecycle: the binding
    # it was published under (`ServiceInstance.binding`). It renders only
    # while that binding is still the id's current one; a config edit since
    # then publishes its own update after `config.changed`. None: render the
    # current instance.
    binding: object | None = None


class Subscription:
    """Async iterator of events. Ends when the bus closes it; `close_reason`
    says why. Use as a context manager so it always unsubscribes."""

    def __init__(self, bus: "EventBus", after_seq: int, max_queue: int):
        self._bus = bus
        self.after_seq = after_seq
        self._queue: asyncio.Queue[Event | None] = asyncio.Queue()
        self._max_queue = max_queue
        self.close_reason: CloseReason | None = None

    def _offer(self, event: Event) -> None:
        if self.close_reason is not None:
            return
        if self._queue.qsize() >= self._max_queue:
            self._close("overflow")
            return
        self._queue.put_nowait(event)

    def _close(self, reason: CloseReason) -> None:
        if self.close_reason is None:
            self.close_reason = reason
            self._bus._subs.discard(self)
            self._queue.put_nowait(None)  # wake the reader

    def close(self) -> None:
        self._close("closed")

    def __aiter__(self) -> AsyncIterator[Event]:
        return self

    async def __anext__(self) -> Event:
        if self.close_reason == "overflow":
            # Don't deliver a stream with a gap: stop at once.
            raise StopAsyncIteration
        event = await self._queue.get()
        if event is None or self.close_reason == "overflow":
            raise StopAsyncIteration
        return event

    def __enter__(self) -> "Subscription":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class EventBus:
    def __init__(self) -> None:
        self._seq = 0
        self._subs: set[Subscription] = set()
        self.closed = False

    @property
    def seq(self) -> int:
        """Seq of the last published event (0 = none yet)."""
        return self._seq

    def publish(
        self,
        type: EventType,
        service_id: str | None = None,
        data: EventData = None,
        *,
        binding: object | None = None,
    ) -> Event:
        """Synchronous; never blocks, never raises because of a subscriber."""
        self._seq += 1
        event = Event(self._seq, type, service_id, data, binding)
        for sub in list(self._subs):
            sub._offer(event)
        return event

    def subscribe(self, max_queue: int = 256) -> Subscription:
        sub = Subscription(self, self._seq, max_queue)
        if self.closed:
            sub.close()  # shutting down: ends at once
        else:
            self._subs.add(sub)
        return sub

    def close(self) -> None:
        """Shutdown: end every subscription, and any later one at once."""
        self.closed = True
        for sub in list(self._subs):
            sub.close()
