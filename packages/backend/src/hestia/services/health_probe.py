"""Health probe for the `/health` view: one observation of a Service. Never raises.

Uses the same observation helpers as `ServiceHealth` (health_check.py), so the
view and the lifecycle can't disagree about what counts as healthy.
"""

from dataclasses import dataclass

import httpx

from hestia.services.driver_base import Observation
from hestia.services.health_check import (
    PROBE_TIMEOUT_S,
    ProbeErrorLog,
    observe_endpoint,
)
from hestia.services.registry import Service


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    status_code: int | None
    latency_ms: float
    error: str | None = None


async def probe(
    client: httpx.AsyncClient, service: Service, errors: ProbeErrorLog | None = None
) -> ProbeResult:
    """HTTP GET of `health_path`, or a TCP connect when `health_path` is null.
    Unexpected errors are reported to `errors` (the instance's, rate-limited)."""
    o = await observe_endpoint(client, service, PROBE_TIMEOUT_S, errors)
    # observe_http and observe_tcp always time themselves.
    assert o.latency_ms is not None
    ok = o.state is Observation.RUNNING
    return ProbeResult(ok, o.status_code, o.latency_ms, None if ok else o.detail)
