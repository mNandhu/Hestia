"""The "starting up" page (P5.5, D31).

A browser opening a page of a sleeping managed service gets a page that says
so instead of a request that hangs until the start is done: the proxy starts
the service in the background and answers at once with `503` and the page
(built by the dashboard build into `web/_hestia/`). The page polls
`/_hestia/status/<id>` and reloads into the app when it's ready.

Only top-level navigations get it (`Sec-Fetch-Mode: navigate` and
`Sec-Fetch-Dest: document`; browsers send fetch metadata only to HTTPS and
localhost origins, so on plain HTTP a GET with `Upgrade-Insecure-Requests: 1`,
which browsers send only on navigations, that accepts `text/html`). API calls, websockets and scripts keep
waiting for the start as before, except for the icons browsers fetch unprompted:
those never wake a service. `wake_page: false` turns it off per service.

The status is unauthenticated, like the proxy port itself. It shows any
service's state, how long it has been in it, how long a good start
usually takes and a failed start's kind and exit code (never command output, D16):
timing the dashboard shows too, and nothing a request couldn't already
trigger. It answers for `none` services and `wake_page: false` too.

With `ask_node` (D40), or an argument with `ask` (D41), the page doesn't wake
the service: it asks first and starts it with `POST /_hestia/start/<id>`. That is
as open as the rest, so it only takes one of the service's own nodes and listed
choices, only while the page would ask, and only from a page of the same host.
`POST /_hestia/cancel/<id>` ends a start in progress (D42) under the same rule; it
can't stop a service that is up.
"""

import html
import json
import logging
import re
import statistics
from pathlib import Path

from starlette.requests import HTTPConnection, Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from hestia.api.errors import error_response
from hestia.api.views import argument_views
from hestia.services.lifecycle_service import LifecycleState
from hestia.services.runtime import Runtime
from hestia.services.service_arguments import Choice
from hestia.services.service_instance import ServiceInstance

log = logging.getLogger(__name__)

PREFIX = "/_hestia"
_PAGE = "wake.html"
# What browsers ask for unprompted, at the root of a site.
_ICON = re.compile(r"favicon\.ico|apple-touch-icon[a-z0-9-]*\.png")
_META = '<meta name="hestia-service" content="" />'
_ASSET_CACHE = "public, max-age=31536000, immutable"
# The page polls once a second; a client honouring Retry-After comes back soon.
_RETRY_AFTER_S = 2
# "Usually takes" is the median of this many recent good starts.
_USUAL_STARTS = 5

# Shown when the dashboard (and so the page) isn't built: plain, and it reloads.
_FALLBACK = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="3"><title>Waking {id} · Hestia</title></head>
<body style="font-family:sans-serif;display:grid;place-items:center;min-height:90vh">
<p>Waking <b>{id}</b>. This page reloads until it's ready.</p></body></html>
"""


def wants_wake_page(request: Request, inst: ServiceInstance) -> bool:
    """A browser's page load of a managed service that isn't ready."""
    lc = inst.lifecycle
    if not (inst.service.wake_page and lc.manages_lifecycle):
        return False
    if lc.state is LifecycleState.READY or request.method != "GET":
        return False
    h = request.headers
    if "sec-fetch-mode" in h:
        return h["sec-fetch-mode"] == "navigate" and h.get("sec-fetch-dest") in (
            "document",
            None,
        )
    return (
        h.get("upgrade-insecure-requests") == "1"
        and "text/html" in h.get("accept", "")
        and "x-requested-with" not in h
    )


def is_icon_request(path: str, inst: ServiceInstance) -> bool:
    """A browser fetching a sleeping service's icon by itself (for the tab, a
    bookmark, an address bar suggestion): nobody asked for the service, so it
    doesn't wake it."""
    lc = inst.lifecycle
    return (
        lc.manages_lifecycle
        and lc.state is not LifecycleState.READY
        and _ICON.fullmatch(path) is not None
    )


def no_icon() -> Response:
    return error_response(
        503, "asleep", "an icon doesn't wake it", {"Cache-Control": "no-store"}
    )


def wake_page(rt: Runtime, inst: ServiceInstance) -> Response:
    """Start the service in the background and answer with the page."""
    page = _page(rt.settings.web_dir)
    lc = inst.lifecycle
    if lc.held:  # kept off (D34): the page says so
        pass
    elif page is None or not _asks(inst):
        rt.wake_soon(inst)
    elif lc.state is LifecycleState.UNKNOWN:
        rt.look_soon(inst)
    sid = html.escape(inst.service.id, quote=True)
    body = (
        page.replace(_META, f'<meta name="hestia-service" content="{sid}" />', 1)
        if page is not None
        else _FALLBACK.format(id=sid)
    )
    return HTMLResponse(
        body,
        status_code=503,
        headers={
            "Retry-After": str(_RETRY_AFTER_S),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
        },
    )


def _page(web_dir: Path) -> str | None:
    try:
        return (web_dir / PREFIX.lstrip("/") / _PAGE).read_text(encoding="utf-8")
    except OSError:
        return None


def _asks_node(inst: ServiceInstance) -> bool:
    return inst.service.ask_node and len(inst.service.nodes) > 1


def _asked_arguments(inst: ServiceInstance) -> list[str]:
    return [name for name, a in inst.service.arguments.items() if a.ask]


def _asks(inst: ServiceInstance) -> bool:
    return _asks_node(inst) or bool(_asked_arguments(inst))


def _asking(rt: Runtime, inst: ServiceInstance) -> bool:
    """The page is waiting for a choice: the service is down (or nothing can
    tell) and nothing is being done about it."""
    lc = inst.lifecycle
    return (
        _asks(inst)
        and not lc.held
        and not rt.waking(inst)
        and lc.current_operation is None
        and lc.state
        in (LifecycleState.COLD, LifecycleState.FAILED, LifecycleState.UNKNOWN)
    )


async def start(request: Request) -> Response:
    rt: Runtime = request.app.state.runtime
    sid = request.path_params["service_id"]
    if not _same_host(request):
        return error_response(
            403, "cross_origin", "request must come from the starting-up page"
        )
    try:
        body = json.loads(await _small_body(request))
    except ValueError:
        body = None
    # After the body: a config edit may have come in while it was read.
    inst = rt.instance(sid)
    if inst is None:
        return error_response(404, "unknown_service", f"unknown service {sid!r}")
    choice = _choice(inst, body)
    if isinstance(choice, Response):
        return choice
    if not _asking(rt, inst):
        # Started, stopped or kept off meanwhile: the page shows what is.
        return error_response(409, "node_in_use", "nothing to choose right now")
    rt.wake_soon(inst, choice)
    return JSONResponse(
        {"id": sid, "node": choice.node, "arguments": choice.arguments},
        status_code=202,
    )


async def cancel(request: Request) -> Response:
    rt: Runtime = request.app.state.runtime
    sid = request.path_params["service_id"]
    if not _same_host(request):
        return error_response(
            403, "cross_origin", "request must come from the starting-up page"
        )
    inst = rt.instance(sid)
    if inst is None:
        return error_response(404, "unknown_service", f"unknown service {sid!r}")
    if not (
        inst.service.wake_page
        and inst.lifecycle.manages_lifecycle
        and await inst.lifecycle.cancel_start()
    ):
        return error_response(409, "not_starting", "no start to cancel")
    return JSONResponse({"id": sid}, status_code=202)


def _choice(inst: ServiceInstance, body: object) -> Choice | Response:
    """What the page picked, or why it can't be: a node if the page asks for
    one, and values of the arguments it asks for."""
    if not isinstance(body, dict):
        body = {}
    node = body.get("node")
    if _asks_node(inst):
        if node not in inst.service.nodes:
            return error_response(400, "unknown_node", "not a node to choose here")
    elif node is not None or not _asks(inst):
        return error_response(400, "unknown_node", "not a node to choose here")
    arguments = body.get("arguments", {})
    asked = _asked_arguments(inst)
    if not isinstance(arguments, dict) or not all(
        name in asked and value in inst.service.arguments[name].choices
        for name, value in arguments.items()
    ):
        return error_response(400, "bad_argument", "not a value to choose here")
    return Choice(node, arguments)


def _same_host(request: Request) -> bool:
    """Browsers say where a POST comes from. Hosts are compared without the
    scheme: behind an HTTPS front (`tailscale serve`) this listener sees HTTP."""
    site = request.headers.get("sec-fetch-site")
    if site is not None and site != "same-origin":
        return False
    origins = request.headers.getlist("origin")
    if not origins:
        return site is not None
    return len(origins) == 1 and (
        origins[0].partition("://")[2] == request.headers.get("host")
    )


async def _small_body(request: Request) -> bytes:
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > 1024:
            raise ValueError("too long")
    return body


async def status(request: HTTPConnection) -> Response:
    rt: Runtime = request.app.state.runtime
    sid = request.path_params["service_id"]
    inst = rt.instance(sid)
    if inst is None:
        return JSONResponse({"error": "unknown service"}, status_code=404)
    lc = inst.lifecycle
    error = lc.last_error
    starts = [
        r.duration_s
        for r in rt.history.operations(sid)
        if r.kind == "start" and r.outcome == "ok"
    ][-_USUAL_STARTS:]
    return JSONResponse(
        {
            "id": sid,
            "state": lc.state.value if lc.manages_lifecycle else None,
            "held": lc.held,
            "for_s": round(lc.state_for(), 1),
            "expected_s": round(statistics.median(starts), 1) if starts else None,
            "error": (
                {"kind": error.kind, "exit_code": error.exit_code}
                if error is not None and lc.state is LifecycleState.FAILED
                else None
            ),
            "retry_in_s": round(lc.cooldown_remaining_s(), 1),
            # Something is under way (a background wake, a start, a stop, a
            # look). If not, a cold or unknown service isn't being woken: the
            # page loads it again, which wakes it.
            "waking": rt.waking(inst) or lc.current_operation is not None,
            # A stop ended the last start (D42): the page doesn't wake it again
            # by itself.
            "cancelled": lc.start_cancelled,
            # The node in use, and those to choose from if the page asks (D40).
            "node": inst.nodes.current if inst.nodes and _asks_node(inst) else None,
            "nodes": (
                inst.service.nodes if _asks_node(inst) and _asking(rt, inst) else None
            ),
            # The arguments to choose while the page asks, else null (D41).
            "arguments": (
                [
                    a.model_dump(include={"name", "label", "value", "choices"})
                    for a in argument_views(inst)
                    if a.name in _asked_arguments(inst)
                ]
                if _asked_arguments(inst) and _asking(rt, inst)
                else None
            ),
        },
        headers={"Cache-Control": "no-store"},
    )


class _Assets(StaticFiles):
    async def check_config(self) -> None:
        pass  # the dashboard may not be built

    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = _ASSET_CACHE
        return response


def routes(web_dir: Path) -> list:
    """The page's own routes on the proxy listener (and later on service ports)."""
    return [
        Route(PREFIX + "/status/{service_id}", status, methods=["GET"]),
        Route(PREFIX + "/start/{service_id}", start, methods=["POST"]),
        Route(PREFIX + "/cancel/{service_id}", cancel, methods=["POST"]),
        Mount(
            PREFIX + "/assets",
            app=_Assets(
                directory=web_dir / PREFIX.lstrip("/") / "assets", check_dir=False
            ),
        ),
    ]
