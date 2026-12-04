"""Health probe for the `/health` view: one observation of a Service. Never raises.

Uses the same observation helpers as `ServiceHealth` (health_check.py), so the
view and the lifecycle can't disagree about what counts as healthy.
"""

import time
from dataclasses import dataclass

import httpx

from hestia.services.driver_base import Observation
from hestia.services.health_check import PROBE_TIMEOUT_S, observe_endpoint
from hestia.services.registry import Service


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    status_code: int | None
    latency_ms: float
    error: str | None = None


async def probe(client: httpx.AsyncClient, service: Service) -> ProbeResult:
    """HTTP GET of `health_path`, or a TCP connect when `health_path` is null."""
    start = time.perf_counter()
    o = await observe_endpoint(client, service, PROBE_TIMEOUT_S)
    latency = o.latency_ms if o.latency_ms is not None else _ms(start)
    ok = o.state is Observation.RUNNING
    return ProbeResult(ok, o.status_code, latency, None if ok else o.detail)


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)
