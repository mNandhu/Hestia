"""Pure ASGI access logging for both gateway listeners.

`status` is what was actually sent (0 = nothing). `outcome`: `finished`
(complete response), `disconnected` (ended early without an error),
`cancelled` (the task was cancelled, e.g. client gone or shutdown) or `error`.
Paths are logged without the query string (it may carry tokens).

Websocket sessions get one line when they end, with `method=WS`: `status` is
101 once accepted, or the refusal's status (403 for a close before accept);
`response_bytes` counts message payloads sent to the client; a session that
got an answer and ended without an error is `finished`.
"""

import asyncio
import logging
from time import perf_counter

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from hestia.core.config import PROXY_PREFIX

log = logging.getLogger("hestia.access")


class AccessLog:
    def __init__(self, app: ASGIApp, listener: str):
        self.app = app
        self.listener = listener

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        started = perf_counter()
        status = 0
        response_bytes = 0
        finished = False
        outcome: str | None = None
        socket = scope["type"] == "websocket"
        method = "WS" if socket else scope["method"]

        async def log_send(message: Message) -> None:
            nonlocal status, response_bytes, finished
            await send(message)
            kind = message["type"]
            if kind in ("http.response.start", "websocket.http.response.start"):
                status = message["status"]
            elif kind == "http.response.body":
                if method != "HEAD":
                    response_bytes += len(message.get("body", b""))
                finished = not message.get("more_body", False)
            elif kind == "websocket.accept":
                status = 101
            elif kind == "websocket.send":
                data = message.get("bytes")
                if data is None:
                    data = (message.get("text") or "").encode()
                response_bytes += len(data)
            elif kind == "websocket.http.response.body":
                response_bytes += len(message.get("body", b""))
            elif kind == "websocket.close" and not status:
                status = 403  # refused before accept

        try:
            await self.app(scope, receive, log_send)
            # A socket that got an answer (accepted or refused) ran its course.
            finished = finished or (socket and status != 0)
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except BaseException:
            outcome = "error"
            raise
        finally:
            path = scope["path"]
            prefix = PROXY_PREFIX + "/"
            service_id = (
                path[len(prefix) :].partition("/")[0] if path.startswith(prefix) else ""
            )
            client = scope.get("client")
            # The starting-up page polls its status every second (D31): only
            # at debug, so one open tab doesn't flood the log.
            level = (
                logging.DEBUG
                if path.startswith("/_hestia/status/") and status == 200
                else logging.INFO
            )
            log.log(
                level,
                "listener=%s client_ip=%s method=%s path=%r status=%d "
                "response_bytes=%d duration_ms=%.3f service_id=%r outcome=%s",
                self.listener,
                client[0] if client else "-",
                method,
                path,
                status,
                response_bytes,
                (perf_counter() - started) * 1000,
                service_id or None,
                outcome or ("finished" if finished else "disconnected"),
            )
