"""Management API errors: one envelope everywhere (D15).

Same shape as the proxy's own errors: `{"kind": ..., "detail": ...}` plus
optional extra fields for that kind (e.g. `fields` for `edit_locked`). Routes
raise `ApiError`; the handlers below also turn FastAPI's HTTPException and
validation errors into the envelope, so clients only ever parse one shape.

Declare non-2xx responses on routes with `responses=errors(404, 409, ...)` so
they show up in `openapi.json`.
"""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException as StarletteHTTPException


class ErrorBody(BaseModel):
    """Every management error. `kind` is stable and machine-readable;
    `detail` is for humans. Some kinds add fields (documented per route)."""

    model_config = ConfigDict(extra="allow")

    kind: str
    detail: str


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        kind: str,
        detail: str,
        *,
        headers: dict[str, str] | None = None,
        **extra: Any,
    ):
        super().__init__(detail)
        self.status = status
        self.kind = kind
        self.detail = detail
        self.headers = headers
        self.extra = extra


def error_response(
    status: int,
    kind: str,
    detail: str,
    headers: dict[str, str] | None = None,
    **extra: Any,
) -> JSONResponse:
    return JSONResponse(
        {"kind": kind, "detail": detail, **extra}, status, headers=headers
    )


_STATUS_KINDS = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    412: "precondition_failed",
    415: "unsupported_media_type",
    428: "precondition_required",
    429: "rate_limited",
    503: "unavailable",
}


# FastAPI falls back to `http.HTTPStatus` phrases, and Python 3.13 renamed this
# one ("Unprocessable Content"): fix it so `openapi.json` is the same everywhere.
_DESCRIPTIONS = {422: {"description": "Unprocessable Entity"}}


def errors(*statuses: int) -> dict[int | str, dict[str, Any]]:
    """`responses=` for a route: these statuses answer with `ErrorBody`."""
    return {s: {"model": ErrorBody, **_DESCRIPTIONS.get(s, {})} for s in statuses}


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, e: ApiError) -> JSONResponse:
        return error_response(e.status, e.kind, e.detail, e.headers, **e.extra)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, e: StarletteHTTPException) -> JSONResponse:
        return error_response(
            e.status_code,
            _STATUS_KINDS.get(e.status_code, "error"),
            str(e.detail),
            getattr(e, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(
        request: Request, e: RequestValidationError
    ) -> JSONResponse:
        problems = [
            {
                "loc": [str(p) for p in err.get("loc", ())],
                "msg": str(err.get("msg", "")),
            }
            for err in e.errors()
        ]
        return error_response(
            422, "invalid_request", "request validation failed", errors=problems
        )
