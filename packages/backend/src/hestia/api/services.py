"""/api/v1/services — read-only view of the registry plus live lifecycle state.

Unauthenticated (management auth is phase 3), so errors carry kind, message,
exit code and hint, never command output (D16).
"""

import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from hestia.services.driver_base import (
    Observation,
    ObservationSource,
    ObserveResult,
    OperationError,
    OperationErrorKind,
)
from hestia.services.health_probe import probe
from hestia.services.lifecycle_service import LifecycleState, OperationKind
from hestia.services.registry import DriverKind, ReadinessMode
from hestia.services.runtime import Runtime, get_runtime
from hestia.services.service_instance import ServiceInstance

router = APIRouter(prefix="/services", tags=["services"])


class ObservationView(BaseModel):
    """The last look at whether the service is up (D18)."""

    state: Observation
    source: ObservationSource
    detail: str | None
    status_code: int | None
    exit_code: int | None
    age_s: float


class OperationErrorView(BaseModel):
    """The last failed start/stop. No command output (D16)."""

    kind: OperationErrorKind
    message: str
    exit_code: int | None
    hint: str | None


class ServiceProblemView(BaseModel):
    """A config problem found at load, e.g. a missing executable (P2.17)."""

    kind: str
    purpose: str
    message: str
    hint: str | None


class ServiceView(BaseModel):
    id: str
    upstream: str
    health_path: str | None
    driver: DriverKind
    # Lifecycle state; None for driver `none` (Hestia doesn't track it).
    state: LifecycleState | None
    in_flight: int
    waiting: int
    idle_s: float
    idle_timeout_s: float | None
    readiness: ReadinessMode
    # `ready` came from readiness `none`: nothing was checked (D22).
    ready_assumed: bool
    last_observation: ObservationView | None
    last_error: OperationErrorView | None
    # Seconds until a request may trigger another start after failures.
    cooldown_s: float
    current_operation: OperationKind | None
    problems: list[ServiceProblemView]


class HealthView(BaseModel):
    id: str
    ok: bool
    status_code: int | None
    latency_ms: float
    error: str | None


def _observation(o: ObserveResult | None) -> ObservationView | None:
    if o is None:
        return None
    return ObservationView(
        state=o.state,
        source=o.source,
        detail=o.detail,
        status_code=o.status_code,
        exit_code=o.exit_code,
        age_s=round(time.monotonic() - o.at, 1),
    )


def _error(e: OperationError | None) -> OperationErrorView | None:
    if e is None:
        return None
    return OperationErrorView(
        kind=e.kind, message=str(e), exit_code=e.exit_code, hint=e.hint
    )


def _view(inst: ServiceInstance) -> ServiceView:
    s, lc = inst.service, inst.lifecycle
    return ServiceView(
        id=s.id,
        upstream=s.upstream_base,
        health_path=s.health_path,
        driver=s.driver,
        state=lc.state if lc.manages_lifecycle else None,
        in_flight=lc.in_flight,
        waiting=lc.waiting,
        idle_s=round(lc.idle_for(), 1),
        idle_timeout_s=s.idle_timeout_s if s.has_driver else None,
        readiness=s.readiness_mode,
        ready_assumed=lc.ready_assumed,
        last_observation=_observation(lc.last_observation),
        last_error=_error(lc.last_error),
        cooldown_s=round(lc.cooldown_remaining_s(), 1),
        current_operation=lc.current_operation,
        problems=[
            ServiceProblemView(
                kind=p.kind, purpose=p.purpose, message=p.message, hint=p.hint
            )
            for p in inst.problems
        ],
    )


def _instance(rt: Runtime, service_id: str) -> ServiceInstance:
    inst = rt.instance(service_id)
    if inst is None:
        raise HTTPException(404, f"unknown service {service_id!r}")
    return inst


@router.get("", response_model=list[ServiceView])
async def list_services(rt: Runtime = Depends(get_runtime)):
    return [_view(i) for i in rt.instances.values()]


@router.get("/{service_id}", response_model=ServiceView)
async def get_service(service_id: str, rt: Runtime = Depends(get_runtime)):
    return _view(_instance(rt, service_id))


@router.get("/{service_id}/health", response_model=HealthView)
async def service_health(service_id: str, rt: Runtime = Depends(get_runtime)):
    s = _instance(rt, service_id).service
    assert rt.client is not None
    r = await probe(rt.client, s)
    return HealthView(
        id=s.id,
        ok=r.ok,
        status_code=r.status_code,
        latency_ms=r.latency_ms,
        error=r.error,
    )
