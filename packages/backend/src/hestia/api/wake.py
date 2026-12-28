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
waiting for the start as before. `wake_page: false` turns it off per service.

The status is unauthenticated, like the proxy port itself. It shows any
service's state, how long it has been in it, how long a good start
usually takes and a failed start's kind and exit code (never command output, D16):
timing the dashboard shows too, and nothing a request couldn't already
trigger. It answers for `none` services and `wake_page: false` too.
"""

import html
import logging
import statistics
from pathlib import Path

from starlette.requests import HTTPConnection, Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from hestia.services.lifecycle_service import LifecycleState
from hestia.services.runtime import Runtime
from hestia.services.service_instance import ServiceInstance

log = logging.getLogger(__name__)

PREFIX = "/_hestia"
_PAGE = "wake.html"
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


def wake_page(rt: Runtime, inst: ServiceInstance) -> Response:
    """Start the service in the background and answer with the page."""
    if not inst.lifecycle.held:  # kept off (D34): the page says so
        rt.wake_soon(inst)
    page = _page(rt.settings.web_dir)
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
        Mount(
            PREFIX + "/assets",
            app=_Assets(
                directory=web_dir / PREFIX.lstrip("/") / "assets", check_dir=False
            ),
        ),
    ]
