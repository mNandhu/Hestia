"""/services/<id>/<path> — transparent proxy routes for HTTP and websockets.
Logic lives in services.proxy_stream / proxy_socket; this maps their errors to
HTTP."""

import math

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from starlette.routing import WebSocketRoute
from starlette.types import Receive, Scope, Send

from hestia.api.errors import error_response as api_error_response
from hestia.api.wake import is_icon_request, no_icon, wake_page, wants_wake_page
from hestia.core.config import PROXY_PREFIX
from hestia.services.lifecycle_service import AdmissionError
from hestia.services.proxy_socket import ProxySocket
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
    if wants_wake_page(request, inst):
        return wake_page(rt, inst)
    if is_icon_request(path, inst):
        return no_icon()
    # Lazy: admission and forwarding run when the server sends the response.
    # Metrics go through the instance's report channel: a request that outlives
    # its instance (a config edit) counts for nobody.
    return ProxyResponse(
        inst.lifecycle,
        inst.upstream.client,
        inst.service,
        path,
        request,
        error_response,
        record_request=inst.reports.request,
        trusted_proxies=rt.settings.trusted_proxies,
        ready=inst.upstream.ready,
    )


async def proxy_socket(scope: Scope, receive: Receive, send: Send) -> None:
    """Raw ASGI websocket endpoint for the same paths (a FastAPI websocket
    route would wrap the channel; the proxy needs it as is)."""
    rt: Runtime = scope["app"].state.runtime
    params = scope.get("path_params", {})
    service_id = params["service_id"]
    inst = rt.instance(service_id)
    if inst is None:
        response = api_error_response(
            404, "unknown_service", f"unknown service {service_id!r}"
        )
        if "websocket.http.response" in scope.get("extensions", {}):
            await response(scope, receive, send)
        else:
            await send({"type": "websocket.close", "code": 1008})
        return
    await ProxySocket(
        inst.lifecycle,
        inst.service,
        params.get("path", ""),
        error_response,
        record_request=inst.reports.request,
        trusted_proxies=rt.settings.trusted_proxies,
        ready=inst.upstream.ready,
        ssl_context=inst.upstream.tls_context,
    )(scope, receive, send)


class _SocketEndpoint:
    """Not a function, so Starlette's WebSocketRoute runs it as raw ASGI."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await proxy_socket(scope, receive, send)


socket_routes = [
    WebSocketRoute(PROXY_PREFIX + "/{service_id}", _SocketEndpoint()),
    WebSocketRoute(PROXY_PREFIX + "/{service_id}/{path:path}", _SocketEndpoint()),
]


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
