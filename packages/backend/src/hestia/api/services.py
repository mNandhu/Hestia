"""/api/v1/services — the registry plus live lifecycle state, and the control
routes (start/stop/restart, D23/D24). Auth is applied by the admin app.

Control routes wait for the operation's final result, bounded by its own
timeouts (`Runtime.control_bound_s`): 200 when it finished, whether it
succeeded (`ok`) or failed (`ok: false` plus `error`); 202 `pending` when the
bound passed first. The operation keeps running either way, and also if the
client goes away; every start/stop ends with an SSE `operation.finished`.
"""

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel

from hestia.api.errors import ApiError, errors
from hestia.api.views import (
    HealthView,
    OperationErrorView,
    OperationRecordView,
    ServiceView,
    error_view,
    operation_record_view,
    service_view,
)
from hestia.services.health_probe import probe
from hestia.services.lifecycle_service import LifecycleError
from hestia.services.runtime import (
    ControlAction,
    Runtime,
    UnknownServiceError,
    get_runtime,
)
from hestia.services.service_instance import ServiceInstance

router = APIRouter(prefix="/services", tags=["services"])

_LIFECYCLE_STATUS = {
    "no_driver": 409,
    "state_unknown": 409,
    "reconfigured": 409,
    "closed": 503,
}


class OperationResultView(BaseModel):
    """The outcome of a start, stop or restart."""

    service_id: str
    action: ControlAction
    # The operation finished and succeeded.
    ok: bool
    # The wait bound passed first (HTTP 202); the operation is still running
    # and its result arrives as SSE `operation.finished`. `ok` is false.
    pending: bool
    error: OperationErrorView | None
    # How long this call waited.
    duration_s: float
    # The service right after the operation (or now, if pending).
    service: ServiceView


_CONTROL_RESPONSES = {
    202: {"model": OperationResultView, "description": "Still running (pending)"},
    **errors(404, 409, 503),
}


def _unknown(service_id: str) -> ApiError:
    return ApiError(404, "unknown_service", f"unknown service {service_id!r}")


def _instance(rt: Runtime, service_id: str) -> ServiceInstance:
    inst = rt.instance(service_id)
    if inst is None:
        raise _unknown(service_id)
    return inst


async def _control(
    rt: Runtime,
    service_id: str,
    action: ControlAction,
    force: bool,
    response: Response,
) -> OperationResultView:
    try:
        r = await rt.control(service_id, action, force)
    except UnknownServiceError:
        raise _unknown(service_id) from None
    except LifecycleError as e:
        raise ApiError(_LIFECYCLE_STATUS[e.kind], e.kind, e.message) from None
    if r.pending:
        response.status_code = 202
    return OperationResultView(
        service_id=service_id,
        action=action,
        ok=r.ok,
        pending=r.pending,
        error=error_view(r.error),
        duration_s=round(r.duration_s, 3),
        service=service_view(r.instance),
    )


@router.get("", response_model=list[ServiceView])
async def list_services(rt: Runtime = Depends(get_runtime)):
    return [service_view(i) for i in rt.instances.values()]


@router.get("/{service_id}", response_model=ServiceView, responses=errors(404))
async def get_service(service_id: str, rt: Runtime = Depends(get_runtime)):
    return service_view(_instance(rt, service_id))


@router.get("/{service_id}/health", response_model=HealthView, responses=errors(404))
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


@router.post(
    "/{service_id}/start",
    response_model=OperationResultView,
    responses=_CONTROL_RESPONSES,
)
async def start_service(
    service_id: str, response: Response, rt: Runtime = Depends(get_runtime)
):
    """Start the service (or join a start in progress) and wait until ready.
    Ignores a failed-start cooldown. 409 `no_driver` for a `none` service,
    409 `state_unknown` if its state can't be observed."""
    return await _control(rt, service_id, "start", False, response)


@router.post(
    "/{service_id}/stop",
    response_model=OperationResultView,
    responses=_CONTROL_RESPONSES,
)
async def stop_service(
    service_id: str,
    response: Response,
    force: bool = Query(False, description="Don't wait for in-flight requests"),
    rt: Runtime = Depends(get_runtime),
):
    """Stop the service: closes admission, waits for in-flight requests
    (unless `force`), stops it. The next proxied request wakes it again."""
    return await _control(rt, service_id, "stop", force, response)


@router.post(
    "/{service_id}/restart",
    response_model=OperationResultView,
    responses=_CONTROL_RESPONSES,
)
async def restart_service(
    service_id: str,
    response: Response,
    force: bool = Query(False, description="Don't wait for in-flight requests"),
    rt: Runtime = Depends(get_runtime),
):
    """A stop (drained unless `force`) then a start; one result. If the stop
    fails, the start isn't attempted."""
    return await _control(rt, service_id, "restart", force, response)


@router.get(
    "/{service_id}/operations",
    response_model=list[OperationRecordView],
    responses=errors(404),
)
async def service_operations(service_id: str, rt: Runtime = Depends(get_runtime)):
    """Recent starts and stops of this service (last 50), oldest first."""
    _instance(rt, service_id)
    return [operation_record_view(r) for r in rt.history.operations(service_id)]
