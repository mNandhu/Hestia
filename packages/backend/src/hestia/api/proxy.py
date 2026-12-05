"""/services/<id>/<path> — transparent proxy route. Logic lives in services.proxy_stream;
this maps its errors to HTTP."""

import math

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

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
        return JSONResponse(
            {"detail": f"unknown service {service_id!r}", "kind": "unknown_service"},
            404,
        )
    assert rt.client is not None, "proxy used outside app lifespan"

    def record_request(status: int, error_kind: str | None, duration_s: float) -> None:
        # A request can outlive its instance during a config edit.
        if rt.instance(service_id) is inst:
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
        return JSONResponse({"detail": str(e), "kind": e.kind}, e.status_code)
    body: dict = {"detail": e.message, "kind": e.kind}
    if e.error is not None:
        # Kind and exit code only: command output is never shown here (D16).
        body["error"] = {"kind": e.error.kind, "exit_code": e.error.exit_code}
    headers = None
    if e.retry_after_s is not None:
        headers = {"Retry-After": str(max(1, math.ceil(e.retry_after_s)))}
    return JSONResponse(body, 503, headers=headers)
