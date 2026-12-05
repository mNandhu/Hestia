"""Pure ASGI access logging for both gateway listeners.

`status` is what was actually sent (0 = nothing). `outcome`: `finished`
(complete response), `disconnected` (ended early without an error),
`cancelled` (the task was cancelled, e.g. client gone or shutdown) or `error`.
Paths are logged without the query string (it may carry tokens).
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
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = perf_counter()
        status = 0
        response_bytes = 0
        finished = False
        outcome: str | None = None
        method = scope["method"]

        async def log_send(message: Message) -> None:
            nonlocal status, response_bytes, finished
            await send(message)
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                if method != "HEAD":
                    response_bytes += len(message.get("body", b""))
                finished = not message.get("more_body", False)

        try:
            await self.app(scope, receive, log_send)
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
            log.info(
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
