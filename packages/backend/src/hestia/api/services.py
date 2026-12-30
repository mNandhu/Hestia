"""/api/v1/services — the registry plus live lifecycle state, and the control
routes (start/stop/restart, D23/D24). Auth is applied by the admin app.

Control routes wait for the operation's final result, bounded by its own
timeouts, including the look that settles a step that failed or ran out of
time (`Runtime.control_bound_s`): 200 when it finished, whether it
succeeded (`ok`) or failed (`ok: false` plus `error`); 202 `pending` when the
bound passed first. The operation keeps running either way, and also if the
client goes away.

History, metrics and SSE `operation.finished` count operations, not actions
(D23): every start or stop the lifecycle runs ends with one record. An action
that runs none (starting a `ready` service, a start or stop settled by its
observation from `unknown`, or refused with 409 `state_unknown`) adds no
record. Every action's outcome is this response or, after a 202, the SSE
`action.finished` with the response's `action_id`.
"""

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field, model_validator

from hestia.api.errors import ApiError, errors
from hestia.api.views import (
    HealthView,
    LogsView,
    OperationErrorView,
    OperationRecordView,
    OptionsView,
    ServiceView,
    error_view,
    operation_record_view,
    options_view,
    service_view,
)
from hestia.services.driver_base import Observation
from hestia.services.health_check import PROBE_TIMEOUT_S, observe_endpoint
from hestia.services.lifecycle_service import LifecycleError
from hestia.services.runtime import (
    ControlAction,
    NoChooseError,
    NoLogsError,
    Runtime,
    UnknownServiceError,
    get_runtime,
)
from hestia.services.service_arguments import Choice
from hestia.services.service_instance import ServiceInstance

router = APIRouter(prefix="/services", tags=["services"])

_LIFECYCLE_STATUS = {
    "no_driver": 409,
    "state_unknown": 409,
    "reconfigured": 409,
    "closed": 503,
    "unknown_node": 400,
    "node_in_use": 409,
    "bad_argument": 400,
    "arguments_in_use": 409,
    "no_choose": 409,
    "start_cancelled": 409,
}


class OperationResultView(BaseModel):
    """The outcome of a start, stop or restart."""

    service_id: str
    action: ControlAction
    action_id: str = Field(
        description="Names this action in its SSE `action.finished`, which "
        "reports how a 202 action ended."
    )
    ok: bool = Field(description="True once the action finishes successfully.")
    pending: bool = Field(
        description="True if the action is still running after the API stops waiting."
    )
    error: OperationErrorView | None
    duration_s: float = Field(description="How many seconds this call waited.")
    service: ServiceView = Field(
        description="Service state when Hestia returned the response."
    )


_CONTROL_RESPONSES = {
    202: {"model": OperationResultView, "description": "The action is still running."},
    **errors(403, 404, 409, 415, 503),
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
    hold: bool = False,
    choice: Choice | None = None,
) -> OperationResultView:
    try:
        r = await rt.control(service_id, action, force, hold, choice)
    except UnknownServiceError:
        raise _unknown(service_id) from None
    except LifecycleError as e:
        raise ApiError(_LIFECYCLE_STATUS[e.kind], e.kind, e.message) from None
    if r.pending:
        response.status_code = 202
    return OperationResultView(
        service_id=service_id,
        action=action,
        action_id=r.action_id,
        ok=r.ok,
        pending=r.pending,
        error=error_view(r.error),
        duration_s=round(r.duration_s, 3),
        service=service_view(r.instance, rt.history),
    )


@router.get("", summary="List services", response_model=list[ServiceView])
async def list_services(rt: Runtime = Depends(get_runtime)):
    return [service_view(i, rt.history) for i in rt.instances.values()]


@router.get(
    "/{service_id}",
    summary="Get service state",
    response_model=ServiceView,
    responses=errors(404),
)
async def get_service(service_id: str, rt: Runtime = Depends(get_runtime)):
    return service_view(_instance(rt, service_id), rt.history)


@router.get(
    "/{service_id}/health",
    summary="Probe a service",
    response_model=HealthView,
    responses=errors(404),
)
async def service_health(service_id: str, rt: Runtime = Depends(get_runtime)):
    """Uses HTTP GET if a health path is configured, or TCP otherwise. The probe
    leaves sleeping services asleep. A failed probe returns 200 with `ok: false`."""
    inst = _instance(rt, service_id)
    s = inst.service
    observation = await observe_endpoint(
        inst.upstream.client, s, PROBE_TIMEOUT_S, inst.health.errors
    )
    assert observation.latency_ms is not None
    ok = observation.state is Observation.RUNNING
    return HealthView(
        id=s.id,
        ok=ok,
        status_code=observation.status_code,
        latency_ms=observation.latency_ms,
        error=None if ok else observation.detail,
    )


@router.get(
    "/{service_id}/logs",
    summary="Read a service's log",
    response_model=LogsView,
    responses=errors(404),
)
async def service_logs(
    service_id: str, response: Response, rt: Runtime = Depends(get_runtime)
):
    """Runs the service's `logs` command and returns what it printed, up to the last
    128 KiB. Leaves sleeping services asleep. A failed command returns 200 with
    `error` set. A service without the command gets 404 `no_logs`."""
    try:
        r = await rt.read_logs(service_id)
    except UnknownServiceError:
        raise _unknown(service_id) from None
    except NoLogsError:
        raise ApiError(
            404, "no_logs", f"service {service_id!r} has no logs command"
        ) from None
    response.headers["Cache-Control"] = "no-store"
    return LogsView(
        output=r.output,
        truncated=r.truncated,
        error=error_view(r.error),
        duration_s=round(r.duration_s, 3),
    )


@router.post(
    "/{service_id}/start",
    summary="Start a service",
    response_description="The action finished. Check ok and error for the outcome.",
    response_model=OperationResultView,
    responses=_CONTROL_RESPONSES,
)
async def start_service(
    service_id: str, response: Response, rt: Runtime = Depends(get_runtime)
):
    """Waits for readiness and joins any start already in progress. A manual start
    bypasses the cooldown after a failed attempt. Returns 409 `start_cancelled` if a
    stop ended the start."""
    return await _control(rt, service_id, "start", False, response)


@router.post(
    "/{service_id}/stop",
    summary="Stop a service",
    response_description="The action finished. Check ok and error for the outcome.",
    response_model=OperationResultView,
    responses=_CONTROL_RESPONSES,
)
async def stop_service(
    service_id: str,
    response: Response,
    force: bool = Query(
        False, description="Skip the wait for in-flight proxy requests."
    ),
    hold: bool = Query(
        False, description="Keep the service off until it is started or resumed."
    ),
    rt: Runtime = Depends(get_runtime),
):
    """Waits for in-flight requests unless `force` is set. A start in progress is
    cancelled, and requests waiting for it get 503 `start_cancelled`. The next proxied request
    can wake the service again, unless `hold` is set: requests then get 503 `held`
    until a manual start or a resume. Restarting Hestia also ends a hold."""
    return await _control(rt, service_id, "stop", force, response, hold)


@router.post(
    "/{service_id}/resume",
    summary="Resume a held service",
    response_model=ServiceView,
    responses=errors(403, 404, 409, 415, 503),
)
async def resume_service(service_id: str, rt: Runtime = Depends(get_runtime)):
    """Ends a hold without starting the service: the next proxied request can wake
    it. Has no effect on a service that is not held."""
    try:
        return service_view(rt.resume(service_id), rt.history)
    except UnknownServiceError:
        raise _unknown(service_id) from None
    except LifecycleError as e:
        raise ApiError(_LIFECYCLE_STATUS[e.kind], e.kind, e.message) from None


class ArgumentChoice(BaseModel):
    arguments: dict[str, str] = Field(
        description="Values by argument name. Arguments left out keep theirs."
    )


class RestartOptions(BaseModel):
    arguments: dict[str, str] = Field(
        default_factory=dict,
        description="Values by argument name. Arguments left out keep theirs.",
    )


@router.post(
    "/{service_id}/restart",
    summary="Restart a service",
    response_description="The action finished. Check ok and error for the outcome.",
    response_model=OperationResultView,
    responses={**_CONTROL_RESPONSES, **errors(400)},
)
async def restart_service(
    service_id: str,
    response: Response,
    body: RestartOptions | None = None,
    force: bool = Query(
        False, description="Skip the wait for in-flight proxy requests."
    ),
    node: str | None = Query(
        None, description="Start it on this node, and use that one from then on."
    ),
    rt: Runtime = Depends(get_runtime),
):
    """Starts the service only if the stop succeeds. `arguments` in the body apply
    from this start on. A start in progress is cancelled and begun again."""
    choice = Choice(node, body.arguments if body else {})
    return await _control(rt, service_id, "restart", force, response, choice=choice)


class NodeChoice(BaseModel):
    node: str = Field(description="One of the service's `nodes`.")


@router.put(
    "/{service_id}/node",
    summary="Choose the node of a service",
    response_model=ServiceView,
    responses=errors(400, 403, 404, 409, 415, 503),
)
async def set_service_node(
    service_id: str, choice: NodeChoice, rt: Runtime = Depends(get_runtime)
):
    """The service uses this node from its next start on, whatever starts it. The
    choice survives a restart of Hestia, and pins the service if it has a `choose`
    command. While the service is up this returns 409 `node_in_use`; a restart with
    `node` moves it."""
    return await _choose(rt, service_id, Choice(choice.node))


@router.put(
    "/{service_id}/arguments",
    summary="Choose the arguments of a service",
    response_model=ServiceView,
    responses=errors(400, 403, 404, 409, 415, 503),
)
async def set_service_arguments(
    service_id: str, choice: ArgumentChoice, rt: Runtime = Depends(get_runtime)
):
    """The service's commands use these values from its next start on, whatever
    starts it. They survive a restart of Hestia, and pin the service if it has a
    `choose` command. While the service is up this returns
    409 `arguments_in_use`; a restart with `arguments` changes them."""
    return await _choose(rt, service_id, Choice(arguments=choice.arguments))


class ServiceChoice(BaseModel):
    """Either `automatic`, or a node, arguments or both."""

    automatic: bool = Field(
        False, description="Let the service's `choose` command decide."
    )
    node: str | None = Field(None, description="One of the service's `nodes`.")
    arguments: dict[str, str] = Field(
        default_factory=dict,
        description="Values by argument name. Arguments left out keep theirs.",
    )

    @model_validator(mode="after")
    def _one_or_the_other(self):
        if self.automatic == (self.node is not None or bool(self.arguments)):
            raise ValueError("give either automatic, or a node or arguments")
        return self


@router.put(
    "/{service_id}/choice",
    summary="Choose what a service starts with",
    response_model=ServiceView,
    responses=errors(400, 403, 404, 409, 415, 503),
)
async def set_service_choice(
    service_id: str, choice: ServiceChoice, rt: Runtime = Depends(get_runtime)
):
    """Sets the node and arguments together, from the next start on. On a service with
    a `choose` command this pins them, and `automatic` lets the command decide again.
    Without the command, `automatic` returns 409 `no_choose`. While the service is up,
    other values return 409 `node_in_use` or `arguments_in_use`; a restart changes
    them."""
    return await _choose(
        rt,
        service_id,
        Choice(how="automatic")
        if choice.automatic
        else Choice(choice.node, choice.arguments),
    )


@router.get(
    "/{service_id}/options",
    summary="List what a service could start with",
    response_model=OptionsView,
    responses=errors(404),
)
async def service_options(
    service_id: str,
    response: Response,
    run: bool = Query(
        True, description="False returns the last answer without running the command."
    ),
    rt: Runtime = Depends(get_runtime),
):
    """Runs the service's `choose` command and returns the options it offers. Leaves
    sleeping services asleep. Calls made while it runs share its answer. A failed command
    returns 200 with `error` set. A service without the command gets 404
    `no_choose`; with `run=false`, one that was never asked gets 404 `no_options`."""
    try:
        read = await rt.read_options(service_id, run)
    except UnknownServiceError:
        raise _unknown(service_id) from None
    except NoChooseError:
        raise ApiError(
            404, "no_choose", f"service {service_id!r} has no choose command"
        ) from None
    if read is None:
        raise ApiError(404, "no_options", "the choose command has not run yet")
    response.headers["Cache-Control"] = "no-store"
    return options_view(read)


async def _choose(rt: Runtime, service_id: str, choice: Choice) -> ServiceView:
    try:
        return service_view(await rt.choose(service_id, choice), rt.history)
    except UnknownServiceError:
        raise _unknown(service_id) from None
    except LifecycleError as e:
        raise ApiError(_LIFECYCLE_STATUS[e.kind], e.kind, e.message) from None


@router.get(
    "/{service_id}/operations",
    summary="List recent service operations",
    response_model=list[OperationRecordView],
    responses=errors(404),
)
async def service_operations(service_id: str, rt: Runtime = Depends(get_runtime)):
    """Returns up to 50 starts and stops, oldest first. History clears on restart or
    when the service is removed."""
    _instance(rt, service_id)
    return [operation_record_view(r) for r in rt.history.operations(service_id)]
