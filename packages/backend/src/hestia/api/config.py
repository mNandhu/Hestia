"""`/api/v1/config`: read and edit the registry file (D4, D5, D19, D27).

Every write sends `If-Match: "<revision>"` from the last read (428 if missing,
412 `stale_revision` if the file changed since, e.g. a hand edit). A write
applies on top of the file as it is on disk now, so it also reloads hand edits.
Logic: `services/config_store.py`.
"""

from typing import Any

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import HTTPConnection

from hestia.api.errors import ApiError, ErrorBody, errors
from hestia.api.views import ConfigChangeView, config_change_view
from hestia.services import config_store
from hestia.services.config_io import ConfigWorkers
from hestia.services.config_store import ConfigEditError, ConfigFile, Services
from hestia.services.registry import FIELD_TIERS, EditLevel, EditTier, field_defaults
from hestia.services.runtime import Runtime, get_runtime

router = APIRouter(prefix="/config", tags=["config"])

_STATUS = {
    "precondition_required": 428,
    "stale_revision": 412,
    "edit_locked": 403,
    "invalid_config": 422,
    "service_busy": 409,
    "unknown_service": 404,
    "shutting_down": 503,
}
_IF_MATCH = "The ETag from the latest config response, including its quotes."
_CONFIG_RESPONSE = {
    200: {
        "headers": {
            "ETag": {
                "description": "The quoted revision of the config file.",
                "schema": {"type": "string"},
            },
        },
    },
}
_WRITE_RESPONSES = {
    **_CONFIG_RESPONSE,
    **errors(415),
    403: {
        "model": ErrorBody,
        "description": "The origin or current edit level blocks the change.",
    },
    409: {
        "model": ErrorBody,
        "description": "A service is busy. Retry when it is idle.",
    },
    412: {
        "model": ErrorBody,
        "description": (
            "The file changed since you read it. `revision` is the file's revision"
            " now, or null if the config path is no longer a regular file."
        ),
    },
    422: {
        "model": ErrorBody,
        "description": (
            "The request body or resulting config is invalid. Kind `invalid_config`"
            " (the resulting config) carries `errors`, one message per service"
            " ID, and `issues`: for each service ID, `{loc, msg}` items. `loc` is"
            ' relative to the service definition (`["timeouts", "read_s"]`, list'
            " indices as strings, `[]` for the service as a whole). Both are `{}`"
            " when the file or the rendered result is at fault, not one service."
            " Kind `invalid_request` (the request body) carries `errors` as a"
            " list of `{loc, msg}` items and no `issues`."
        ),
    },
    428: {"model": ErrorBody, "description": "Send the current revision in If-Match."},
    503: {
        "model": ErrorBody,
        "description": "Hestia is shutting down. Nothing was written.",
    },
}
# DELETE has no body: its 422 is only ever the resulting config.
_DELETE_RESPONSES = {
    **_WRITE_RESPONSES,
    **errors(404),
    422: {
        "model": ErrorBody,
        "description": (
            "The resulting config is invalid (kind `invalid_config`), for example"
            " because another service in the file was broken by hand. It carries"
            " `errors`, one message per service ID, and `issues`: for each"
            " service ID, `{loc, msg}` items. Both are `{}` when the file itself"
            " is at fault, not one service."
        ),
    },
}


class ConfigView(BaseModel):
    revision: str = Field(description="Revision of the config file on disk.")
    running_revision: str | None = Field(
        description="Revision loaded by the gateway, or null if it did not load a file."
    )
    edit_level: EditLevel
    proxy_port: int
    # Services are also at `<id>.<service_domain>` on the proxy's port (D35).
    service_domain: str | None
    tiers: dict[str, EditTier] = Field(description="Edit tier for each service field.")
    defaults: dict[str, Any] = Field(
        description="Value of each optional service field when the definition omits it."
    )
    services: dict[str, dict[str, Any]] = Field(
        description="Service definitions as written on disk, with environment variable values omitted."
    )


class ConfigWriteView(ConfigView):
    synced: bool = Field(
        description=(
            "False if the file was replaced, and the gateway reloaded, but syncing"
            " its directory failed: the change may not survive a crash or power"
            " loss. True otherwise, including when the file did not change."
        )
    )


class ConfigUpdate(BaseModel):
    """The complete service registry, keyed by service ID."""

    model_config = ConfigDict(extra="forbid")

    services: dict[str, dict[str, Any]] = Field(
        examples=[{"example": {"upstream": "http://example.test:8080"}}]
    )


def _view(rt: Runtime, f: ConfigFile, response: Response) -> ConfigView:
    response.headers["ETag"] = f'"{f.revision}"'
    return ConfigView(
        revision=f.revision,
        running_revision=rt.registry.revision,
        edit_level=rt.settings.config_edits,
        proxy_port=rt.proxy_port or rt.settings.port,
        service_domain=rt.settings.service_domain,
        tiers=FIELD_TIERS,
        defaults=field_defaults(),
        services=config_store.disk_view(f.services),
    )


def _api_error(e: ConfigEditError) -> ApiError:
    return ApiError(_STATUS[e.kind], e.kind, e.message, **e.extra)


def get_config_io(conn: HTTPConnection) -> ConfigWorkers:
    """FastAPI dependency: the management app's config I/O threads."""
    return conn.app.state.config_io


async def _write(
    rt: Runtime, io: ConfigWorkers, if_match: str | None, edit, response: Response
) -> ConfigWriteView:
    try:
        written = await config_store.apply_edit(rt, if_match, edit, io=io)
    except ConfigEditError as e:
        raise _api_error(e) from None
    view = _view(rt, written.file, response)
    return ConfigWriteView(**view.model_dump(), synced=written.synced)


@router.get(
    "",
    summary="Read the service registry",
    response_model=ConfigView,
    responses={**_CONFIG_RESPONSE, **errors(422)},
)
async def get_config(response: Response, rt: Runtime = Depends(get_runtime)):
    """Compare `revision` with `running_revision` to see whether the gateway has
    loaded the file on disk."""
    try:
        f = config_store.read_config(rt.settings.config_path)
    except ConfigEditError as e:
        raise _api_error(e) from None
    return _view(rt, f, response)


@router.put(
    "",
    summary="Replace the service registry",
    response_model=ConfigWriteView,
    responses=_WRITE_RESPONSES,
)
async def replace_config(
    body: ConfigUpdate,
    response: Response,
    if_match: str | None = Header(None, description=_IF_MATCH),
    rt: Runtime = Depends(get_runtime),
    io: ConfigWorkers = Depends(get_config_io),
):
    """Any service omitted from the request is removed."""
    return await _write(rt, io, if_match, lambda _: body.services, response)


@router.put(
    "/services/{service_id}",
    summary="Create or replace a service definition",
    response_model=ConfigWriteView,
    responses=_WRITE_RESPONSES,
)
async def put_config_service(
    service_id: str,
    body: dict[str, Any],
    response: Response,
    if_match: str | None = Header(None, description=_IF_MATCH),
    rt: Runtime = Depends(get_runtime),
    io: ConfigWorkers = Depends(get_config_io),
):
    """Send the full definition, such as `{"upstream": "http://example.test:8080"}`.
    The path supplies the ID."""

    def edit(current: Services) -> Services:
        return {**current, service_id: body}

    return await _write(rt, io, if_match, edit, response)


@router.delete(
    "/services/{service_id}",
    summary="Remove a service definition",
    response_model=ConfigWriteView,
    responses=_DELETE_RESPONSES,
)
async def delete_config_service(
    service_id: str,
    response: Response,
    if_match: str | None = Header(None, description=_IF_MATCH),
    rt: Runtime = Depends(get_runtime),
    io: ConfigWorkers = Depends(get_config_io),
):
    """The upstream stays in its current state, and in-flight requests can finish."""

    def edit(current: Services) -> Services:
        if service_id not in current and rt.instance(service_id) is None:
            raise ConfigEditError("unknown_service", f"unknown service {service_id!r}")
        return {k: v for k, v in current.items() if k != service_id}

    return await _write(rt, io, if_match, edit, response)


@router.get(
    "/history",
    summary="List recent config changes",
    response_model=list[ConfigChangeView],
)
async def config_history(rt: Runtime = Depends(get_runtime)):
    """Returns up to 50 changes applied through the API, oldest first. History clears
    on restart."""
    return [config_change_view(r) for r in rt.history.config_changes()]
