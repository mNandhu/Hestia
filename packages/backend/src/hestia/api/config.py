"""`/api/v1/config`: read and edit the registry file (D4, D5, D19, D27).

Every write sends `If-Match: "<revision>"` from the last read (428 if missing,
412 `stale_revision` if the file changed since, e.g. a hand edit). A write
applies on top of the file as it is on disk now, so it also reloads hand edits.
Logic: `services/config_store.py`.
"""

from typing import Any

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, ConfigDict

from hestia.api.errors import ApiError, errors
from hestia.api.views import ConfigChangeView, config_change_view
from hestia.services import config_store
from hestia.services.config_store import ConfigEditError, ConfigFile, Services
from hestia.services.registry import FIELD_TIERS, EditLevel, EditTier
from hestia.services.runtime import Runtime, get_runtime

router = APIRouter(prefix="/config", tags=["config"])

_STATUS = {
    "precondition_required": 428,
    "stale_revision": 412,
    "edit_locked": 403,
    "invalid_config": 422,
    "service_busy": 409,
    "unknown_service": 404,
}
_WRITE_ERRORS = errors(403, 404, 409, 412, 422, 428)


class ConfigView(BaseModel):
    # Revision of the file's bytes now; send it back as If-Match.
    revision: str
    # Revision the running services were loaded from (differs after a hand edit
    # until the next write or restart; None if not loaded from a file).
    running_revision: str | None
    edit_level: EditLevel
    # Edit tier of every service field (D27).
    tiers: dict[str, EditTier]
    # Services as written in the file: only the fields set there, no defaults.
    # (A hand-edited `env` with values shows its names only.)
    services: dict[str, dict[str, Any]]


class ConfigUpdate(BaseModel):
    """The whole set of services (replaces every one)."""

    model_config = ConfigDict(extra="forbid")

    services: dict[str, dict[str, Any]]


def _view(rt: Runtime, f: ConfigFile, response: Response) -> ConfigView:
    response.headers["ETag"] = f'"{f.revision}"'
    return ConfigView(
        revision=f.revision,
        running_revision=rt.registry.revision,
        edit_level=rt.settings.config_edits,
        tiers=FIELD_TIERS,
        services=config_store.disk_view(f.services),
    )


def _api_error(e: ConfigEditError) -> ApiError:
    return ApiError(_STATUS[e.kind], e.kind, e.message, **e.extra)


async def _write(rt: Runtime, if_match: str | None, edit, response: Response):
    try:
        written = await config_store.apply_edit(rt, if_match, edit)
    except ConfigEditError as e:
        raise _api_error(e) from None
    return _view(rt, written, response)


@router.get("", response_model=ConfigView, responses=errors(422))
async def get_config(response: Response, rt: Runtime = Depends(get_runtime)):
    try:
        f = config_store.read_config(rt.settings.config_path)
    except ConfigEditError as e:
        raise _api_error(e) from None
    return _view(rt, f, response)


@router.put("", response_model=ConfigView, responses=_WRITE_ERRORS)
async def replace_config(
    body: ConfigUpdate,
    response: Response,
    if_match: str | None = Header(None),
    rt: Runtime = Depends(get_runtime),
):
    return await _write(rt, if_match, lambda _: body.services, response)


@router.put(
    "/services/{service_id}", response_model=ConfigView, responses=_WRITE_ERRORS
)
async def put_config_service(
    service_id: str,
    body: dict[str, Any],
    response: Response,
    if_match: str | None = Header(None),
    rt: Runtime = Depends(get_runtime),
):
    """Create or replace one service (its whole definition)."""

    def edit(current: Services) -> Services:
        return {**current, service_id: body}

    return await _write(rt, if_match, edit, response)


@router.delete(
    "/services/{service_id}", response_model=ConfigView, responses=_WRITE_ERRORS
)
async def delete_config_service(
    service_id: str,
    response: Response,
    if_match: str | None = Header(None),
    rt: Runtime = Depends(get_runtime),
):
    """Remove a service. Its instance is relinquished: left as it is (a running
    service keeps running), its in-flight requests finish."""

    def edit(current: Services) -> Services:
        if service_id not in current and rt.instance(service_id) is None:
            raise ConfigEditError("unknown_service", f"unknown service {service_id!r}")
        return {k: v for k, v in current.items() if k != service_id}

    return await _write(rt, if_match, edit, response)


@router.get("/history", response_model=list[ConfigChangeView])
async def config_history(rt: Runtime = Depends(get_runtime)):
    """Config changes made through the API since startup, oldest first."""
    return [config_change_view(r) for r in rt.history.config_changes()]
