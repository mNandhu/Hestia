"""Process-local counters recorded on the gateway's event loop."""

from dataclasses import asdict, dataclass, field
from time import monotonic

from hestia.services.history import OperationRecord, OperationTrigger


@dataclass
class WakeMetrics:
    count: int = 0
    ok: int = 0
    failed: int = 0
    total_duration_s: float = 0.0
    last_duration_s: float = 0.0
    max_duration_s: float = 0.0


@dataclass
class ServiceMetrics:
    requests_total: int = 0
    status_classes: dict[str, int] = field(
        default_factory=lambda: {"2xx": 0, "3xx": 0, "4xx": 0, "5xx": 0}
    )
    errors: dict[str, int] = field(default_factory=dict)
    wakes: WakeMetrics = field(default_factory=WakeMetrics)
    stops: dict[OperationTrigger, int] = field(
        default_factory=lambda: {"request": 0, "idle": 0, "manual": 0}
    )


class Metrics:
    def __init__(self) -> None:
        self._started = monotonic()
        self._services: dict[str, ServiceMetrics] = {}

    def _service(self, service_id: str) -> ServiceMetrics:
        counters = self._services.get(service_id)
        if counters is None:
            counters = self._services[service_id] = ServiceMetrics()
        return counters

    def record_request(
        self, service_id: str, status: int, error_kind: str | None, duration_s: float
    ) -> None:
        """One proxied request finished. Unknown service IDs are skipped by the
        route. `status` is the status sent to the client, or 0 before headers.
        `error_kind` also records failures that happen after headers."""
        counters = self._service(service_id)
        counters.requests_total += 1
        if 200 <= status < 600:
            counters.status_classes[f"{status // 100}xx"] += 1
        if error_kind is not None:
            counters.errors[error_kind] = counters.errors.get(error_kind, 0) + 1

    def record_operation(self, rec: OperationRecord) -> None:
        """A start or stop finished. Cancelled starts count as failed wakes."""
        counters = self._service(rec.service_id)
        if rec.kind == "stop":
            counters.stops[rec.trigger] += 1
            return

        wakes = counters.wakes
        wakes.count += 1
        if rec.outcome == "ok":
            wakes.ok += 1
        else:
            wakes.failed += 1
        wakes.total_duration_s += rec.duration_s
        wakes.last_duration_s = rec.duration_s
        wakes.max_duration_s = max(wakes.max_duration_s, rec.duration_s)

    def forget(self, service_id: str) -> None:
        """A service left the registry."""
        self._services.pop(service_id, None)

    def snapshot(self) -> dict:
        return {
            "uptime_s": monotonic() - self._started,
            "services": {
                service_id: asdict(counters)
                for service_id, counters in self._services.items()
            },
        }
