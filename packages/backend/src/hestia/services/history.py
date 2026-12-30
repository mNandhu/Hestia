"""Bounded in-memory history (D16, D23, P3.10): recent start/stop operations per
service and recent config changes. Lost on restart by design.
"""

import statistics
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from hestia.services.driver_base import OperationError

if TYPE_CHECKING:
    # Type-only: lifecycle_service imports this module.
    from hestia.services.lifecycle_service import LifecycleState
    from hestia.services.service_options import Option

HISTORY_LIMIT = 50
# "Usually takes" is the median of this many recent good starts.
USUAL_STARTS = 5

# Who asked: a proxied request (wake), the idle monitor, or the control API.
OperationTrigger = Literal["request", "idle", "manual"]
OperationOutcome = Literal["ok", "error", "cancelled"]


@dataclass(frozen=True)
class OperationRecord:
    service_id: str
    kind: Literal["start", "stop"]
    trigger: OperationTrigger
    # Wall-clock start (time.time()), for display.
    started_at: float
    duration_s: float
    outcome: OperationOutcome
    # Lifecycle state right after the operation ended.
    final_state: "LifecycleState"
    error: OperationError | None = None
    force: bool = False  # stop only: skipped the drain
    # start only: what its `choose` command decided, and why (D43)
    choice: "Option | None" = None


@dataclass(frozen=True)
class ConfigChangeRecord:
    at: float  # time.time()
    revision_before: str | None
    revision_after: str
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    # service id -> names of changed fields
    changed: dict[str, tuple[str, ...]] = field(default_factory=dict)


class History:
    def __init__(self, limit: int = HISTORY_LIMIT):
        self._limit = limit
        self._ops: dict[str, deque[OperationRecord]] = {}
        self._config: deque[ConfigChangeRecord] = deque(maxlen=limit)

    def add_operation(self, rec: OperationRecord) -> None:
        ring = self._ops.get(rec.service_id)
        if ring is None:
            ring = self._ops[rec.service_id] = deque(maxlen=self._limit)
        ring.append(rec)

    def operations(self, service_id: str) -> list[OperationRecord]:
        """Oldest first."""
        return list(self._ops.get(service_id, ()))

    def usual_start_s(self, service_id: str) -> float | None:
        """How long a good start usually takes, or None before the first one."""
        starts = [
            r.duration_s
            for r in self._ops.get(service_id, ())
            if r.kind == "start" and r.outcome == "ok"
        ][-USUAL_STARTS:]
        return round(statistics.median(starts), 1) if starts else None

    def forget(self, service_id: str) -> None:
        """A service left the registry."""
        self._ops.pop(service_id, None)

    def add_config_change(self, rec: ConfigChangeRecord) -> None:
        self._config.append(rec)

    def config_changes(self) -> list[ConfigChangeRecord]:
        """Oldest first."""
        return list(self._config)
