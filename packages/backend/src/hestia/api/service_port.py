"""A service's own listener (P5.6, D32): `port: 7670` serves the service at
the root of `hestia:7670`, for apps whose pages use root-absolute paths
(`/login`, `/assets/...`) and so break under `/services/<id>/`.

Each request is handed to the proxy app as `/services/<id><path>`, so it goes
the same way as one on the shared path: admission and its lease, the wake
page, websockets, metrics and the access log. Only `X-Forwarded-Prefix` is
left out (there is none). The service is looked up per request: an edit that
moves a `port:` to another service applies at once, and a listener whose
`port:` was removed answers 404 while it closes.

`/_hestia/` stays Hestia's on these ports too (the wake page's assets and
status); its status answers for this port's service only.
"""

from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from hestia.api.errors import error_response
from hestia.api.wake import PREFIX as WAKE_PREFIX
from hestia.core.config import PROXY_PREFIX
from hestia.services.proxy_stream import PORT_SCOPE_KEY
from hestia.services.runtime import Runtime
from hestia.services.service_instance import ServiceInstance


def service_port_app(app: ASGIApp, runtime: Runtime, port: int) -> ASGIApp:
    async def app_(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await app(scope, receive, send)
            return
        inst = runtime.service_on_port(port)
        if inst is None:
            await _not_found(scope, receive, send, f"no service on port {port}")
            return
        await serve_at_root(app, inst, port, scope, receive, send)

    return app_


async def serve_at_root(
    app: ASGIApp,
    inst: ServiceInstance,
    via: int | str,
    scope: Scope,
    receive: Receive,
    send: Send,
) -> None:
    """Hand the request to the proxy app as `/services/<id><path>`. `via`: the
    port or host name (D35) that named the service."""
    path: str = scope["path"]
    if any(
        path.startswith(f"{WAKE_PREFIX}/{of}/")
        and path != f"{WAKE_PREFIX}/{of}/{inst.service.id}"
        for of in ("status", "start")
    ):
        # The page here only ever asks for its own service.
        await _not_found(scope, receive, send, "unknown service")
        return
    scope = {**scope, PORT_SCOPE_KEY: via}
    if not path.startswith(WAKE_PREFIX + "/"):
        prefix = f"{PROXY_PREFIX}/{inst.service.id}"
        scope["path"] = prefix + path
        if raw := scope.get("raw_path"):
            scope["raw_path"] = prefix.encode() + raw
    await app(scope, receive, send)


async def _not_found(scope: Scope, receive: Receive, send: Send, detail: str) -> None:
    await refuse(error_response(404, "unknown_service", detail), scope, receive, send)


async def refuse(
    response: Response, scope: Scope, receive: Receive, send: Send
) -> None:
    if scope["type"] == "http" or "websocket.http.response" in scope.get(
        "extensions", {}
    ):
        await response(scope, receive, send)
    else:
        await send({"type": "websocket.close", "code": 1008})
