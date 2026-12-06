"""/services/<id>/<path> — transparent proxy route. Logic lives in services.proxy_stream;
this maps its errors to HTTP."""

import math

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from hestia.api.errors import error_response as api_error_response
from hestia.core.config import PROXY_PREFIX
from hestia.services.lifecycle_service import AdmissionError
from hestia.services.proxy_stream import ProxyResponse, UpstreamError
from hestia.services.runtime import Runtime, get_runtime

router = APIRouter(include_in_schema=False)

METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]


@router.api_route(PROXY_PREFIX + "/{service_id}", methods=METHODS)
@router.api_route(PROXY_PREFIX + "/{service_id}/{path:path}", methods=METHODS)
async def proxy(
    service_id: str,
    request: Request,
    path: str = "",
    rt: Runtime = Depends(get_runtime),
) -> Response:
    inst = rt.instance(service_id)
    if inst is None:
        # Unknown IDs have no metric bucket.
        return api_error_response(
            404, "unknown_service", f"unknown service {service_id!r}"
        )
    assert rt.client is not None, "proxy used outside app lifespan"

    def record_request(status: int, error_kind: str | None, duration_s: float) -> None:
        # A request can outlive its instance during a config edit.
        if rt.instance_set.is_current(inst):
            rt.metrics.record_request(service_id, status, error_kind, duration_s)

    # Lazy: admission and forwarding run when the server sends the response.
    return ProxyResponse(
        inst.lifecycle,
        rt.client,
        inst.service,
        path,
        request,
        error_response,
        record_request=record_request,
    )


def error_response(e: AdmissionError | UpstreamError) -> Response:
    if isinstance(e, UpstreamError):
        return api_error_response(e.status_code, e.kind, str(e))
    extra = {}
    if e.error is not None:
        # Kind and exit code only: command output is never shown here (D16).
        extra["error"] = {"kind": e.error.kind, "exit_code": e.error.exit_code}
    headers = None
    if e.retry_after_s is not None:
        headers = {"Retry-After": str(max(1, math.ceil(e.retry_after_s)))}
    return api_error_response(503, e.kind, e.message, headers, **extra)
