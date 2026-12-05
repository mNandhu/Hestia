"""Pure ASGI guard for the management app (D26). Never `BaseHTTPMiddleware`.

For every request that isn't GET/HEAD/OPTIONS:
- if headers indicate a body, it must be `application/json` (else 415), and
- if there is no `Authorization` header (cookie auth, login), `Origin` or
  `Sec-Fetch-Site` must show the request came from the management origin itself
  (`Origin` == scheme://Host of the request, or `Sec-Fetch-Site: same-origin`),
  else 403 `cross_origin`. A present but mismatched `Origin` is 403 even with
  a bearer header. The separate proxy listener is cross-origin.

Websocket handshakes (none today; future-proofing) get the same origin rule
regardless of method, since browsers send cookies on cross-site handshakes:
a refused one is closed before it is accepted (the server answers 403).
"""

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from hestia.api.errors import error_response


class ManagementGuard:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            if _same_origin(scope, Headers(scope=scope)):
                await self.app(scope, receive, send)
            else:
                await receive()  # websocket.connect
                await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http" or scope["method"] in {"GET", "HEAD", "OPTIONS"}:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        content_length = headers.get("content-length", "").strip()
        has_body = "transfer-encoding" in headers or (
            content_length.isdecimal() and bool(content_length.strip("0"))
        )
        media_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if has_body and media_type != "application/json":
            response = error_response(
                415, "unsupported_media_type", "request body must be application/json"
            )
            await response(scope, receive, send)
            return

        if not _same_origin(scope, headers):
            response = error_response(
                403, "cross_origin", "request must come from the management origin"
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


_HTTP_SCHEME = {"ws": "http", "wss": "https"}


def _same_origin(scope: Scope, headers: Headers) -> bool:
    origins = headers.getlist("origin")
    host = headers.get("host")
    if origins:
        scheme = scope.get("scheme", "http")
        scheme = _HTTP_SCHEME.get(scheme, scheme)
        return bool(host) and origins == [f"{scheme}://{host}"]
    return "authorization" in headers or headers.get("sec-fetch-site") == "same-origin"
