"""Websocket proxy: admit one handshake to a Service, open the same socket
upstream, and relay messages both ways until either side closes (P5.1).

The rules of `proxy_stream` hold here too:
- The socket holds a lifecycle `Lease` from admission until the upstream
  socket is closed, and releases it exactly once however the session ends. An
  open socket counts as in flight, so idle stop leaves the service alone while
  one is open (and a draining stop waits for it, unless forced).
- The handshake waits for a cold start like any request; a client that leaves
  meanwhile frees its waiter slot and nothing is opened upstream.
- Messages are relayed one at a time as they arrive; nothing is collected.
- Refusals before the client socket is accepted are HTTP responses (the ASGI
  `websocket.http.response` extension): admission errors, an unreachable
  upstream, or the upstream's own refusal with its status and body.
- The upstream socket is closed inside a shielded, bounded scope.
- A forced stop of the service closes its open sockets (1001) before the
  stop command runs; a draining stop waits for them.
- Upstream redirects are relayed to the client, never followed (as for HTTP).
- A refusal's body is read whole (the `websockets` client limits it to 1 MiB;
  a larger one is a 502).
- Writes to the upstream are bounded by the service's `read_s`, like an HTTP
  request body: an upstream that stops reading ends the session with 1014.

Each hop negotiates its own extensions (compression); subprotocols pass
through: the client's offer goes upstream, the upstream's choice comes back.
"""

import logging
import ssl
from collections.abc import Sequence
from contextlib import nullcontext
from time import perf_counter

import anyio
from starlette.requests import HTTPConnection
from starlette.responses import Response
from starlette.types import Receive, Scope, Send
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus
from websockets.frames import EXTERNAL_CLOSE_CODES, CloseCode

from hestia.core.config import IPNetwork
from hestia.services.lifecycle_service import AdmissionError, ServiceLifecycle
from hestia.services.proxy_stream import (
    ErrorRenderer,
    RequestRecorder,
    UpstreamError,
    UpstreamReady,
    UpstreamTimeout,
    _request_headers,
    _unreachable,
    _until_disconnect,
    _upstream_target,
    admit,
    strip_hop_by_hop,
    strip_session_cookies,
)
from hestia.services.registry import Service

log = logging.getLogger(__name__)

# Same as uvicorn's `ws_max_size` default, so both hops take the same messages.
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
# Bound on the upstream closing handshake; after it the connection is dropped.
CLOSE_TIMEOUT_S = 2.0

# Negotiated per hop (key, accept, extensions) or set from the handshake result
# (protocol); never copied from one hop to the other.
_HANDSHAKE_HEADERS = frozenset(
    {
        b"sec-websocket-key",
        b"sec-websocket-version",
        b"sec-websocket-accept",
        b"sec-websocket-extensions",
        b"sec-websocket-protocol",
    }
)
# The server adds its own; copies from the upstream would be duplicated.
_SERVER_HEADERS = frozenset({b"date", b"server", b"content-length"})

_WS_SCHEME = {"http": "ws", "https": "wss"}
# Messages buffered from the upstream while the client is slow to read.
MAX_QUEUE = 4


class _connect(connect):
    """`connect` without redirect following: a 3xx surfaces as InvalidStatus
    and goes back to the client, so Hestia never dials a host the service
    definition didn't name (with the client's headers)."""

    def process_redirect(self, exc: Exception) -> Exception | str:
        return exc


def _sendable(code: int) -> bool:
    return code in EXTERNAL_CLOSE_CODES or 3000 <= code < 5000


def _to_upstream_code(code: int) -> int:
    """The client's close code, as Hestia can send it upstream. 1005/1006 only
    describe how the client went (no code, no close frame), and 1012 is
    Hestia restarting, not the upstream: those become 1000 / 1001."""
    if code == CloseCode.NO_STATUS_RCVD:
        return CloseCode.NORMAL_CLOSURE
    if code == CloseCode.SERVICE_RESTART or not _sendable(code):
        return CloseCode.GOING_AWAY
    return code


def _filtered(raw: Sequence[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    return [
        (k, v)
        for k, v in strip_session_cookies(strip_hop_by_hop(list(raw)), b"set-cookie")
        if k.lower() not in _HANDSHAKE_HEADERS and k.lower() not in _SERVER_HEADERS
    ]


def _raw(headers) -> list[tuple[bytes, bytes]]:
    return [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in headers.raw_items()
    ]


class ProxySocket:
    """One proxied websocket session, run as a raw ASGI app for a websocket
    scope. Like `ProxyResponse`, it owns the lease from grant to release."""

    def __init__(
        self,
        lifecycle: ServiceLifecycle,
        service: Service,
        path: str,
        render_error: ErrorRenderer,
        *,
        record_request: RequestRecorder | None = None,
        trusted_proxies: Sequence[IPNetwork] = (),
        ready: UpstreamReady | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ):
        self._lifecycle = lifecycle
        self._ready = ready
        self._ssl = ssl_context
        self._service = service
        self._path = path
        self._render_error = render_error
        self._record_request = record_request
        self._trusted_proxies = trusted_proxies
        self._status = 0
        self._error_kind: str | None = None
        # A forced stop of the service ends the session (`Lease.open_socket`).
        self._cut = False
        self._relay_scope: anyio.CancelScope | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = perf_counter()
        try:
            await self._session(scope, receive, send)
        except Exception:
            self._error_kind = self._error_kind or "internal_error"
            raise
        except BaseException:
            # Cancelled (forced shutdown): the client got no clean end.
            self._error_kind = self._error_kind or "client_closed"
            raise
        finally:
            if self._record_request is not None:
                try:
                    self._record_request(
                        self._status, self._error_kind, perf_counter() - started
                    )
                except Exception:
                    log.exception("recording metrics for %s failed", self._service.id)

    async def _session(self, scope: Scope, receive: Receive, send: Send) -> None:
        first = await receive()
        if first["type"] != "websocket.connect":
            self._error_kind = "client_closed"
            return
        conn = HTTPConnection(scope)
        try:
            lease = await admit(self._lifecycle, conn, receive)
        except AdmissionError as e:
            await self._refuse(scope, receive, send, self._error(e))
            return
        if lease is None:
            self._error_kind = "client_closed"
            return
        with lease:  # released on any exit, cancellation included
            upstream = None
            try:
                upstream = await self._open_unless_left(conn, receive)
            except InvalidStatus as e:
                lease.release()
                response = e.response
                refusal = Response(bytes(response.body or b""), response.status_code)
                refusal.raw_headers += _filtered(_raw(response.headers))
                await self._refuse(scope, receive, send, refusal)
                return
            except UpstreamError as e:
                lease.release()
                await self._refuse(scope, receive, send, self._error(e))
                return
            if upstream is None:
                self._error_kind = "client_closed"
                return
            try:
                try:
                    await send(
                        {
                            "type": "websocket.accept",
                            "subprotocol": upstream.subprotocol,
                            "headers": _filtered(_raw(upstream.response.headers)),
                        }
                    )
                except (OSError, RuntimeError):
                    # The client went away during the handshake: uvicorn's
                    # ClientDisconnected, or RuntimeError once it closed.
                    self._error_kind = "client_closed"
                    return
                self._status = 101
                lease.open_socket(self._cut_now)
                await self._relay(upstream, receive, send)
            finally:
                # Close first: the service isn't idle until the upstream hop
                # is gone. A refusal above opened nothing.
                try:
                    await _close(upstream, CloseCode.GOING_AWAY)
                finally:
                    lease.release()

    def _cut_now(self) -> None:
        self._cut = True
        if self._relay_scope is not None:
            self._relay_scope.cancel()

    def _error(self, e: AdmissionError | UpstreamError) -> Response:
        self._error_kind = e.kind
        return self._render_error(e)

    async def _refuse(
        self, scope: Scope, receive: Receive, send: Send, response: Response
    ) -> None:
        """Answer the handshake with an HTTP response. Without the denial
        extension, the server refuses a socket closed before accept with 403."""
        try:
            if "websocket.http.response" in scope.get("extensions", {}):
                await response(scope, receive, send)
                self._status = response.status_code
            else:
                await send(
                    {"type": "websocket.close", "code": CloseCode.INTERNAL_ERROR}
                )
                self._status = 403
        except OSError:
            self._error_kind = self._error_kind or "client_closed"

    async def _open_unless_left(
        self, conn: HTTPConnection, receive: Receive
    ) -> ClientConnection | None:
        """`_open`, unless the client leaves first (None): a stalled upstream
        handshake must not hold the lease for a client that's gone."""
        opened: ClientConnection | None = None
        error: Exception | None = None
        left = False

        async def open_() -> None:
            nonlocal opened, error
            try:
                opened = await self._open(conn)
            except Exception as e:  # re-raised below, outside the task group
                error = e
            tg.cancel_scope.cancel()

        async def watch() -> None:
            nonlocal left
            await _until_disconnect(receive)
            left = True
            tg.cancel_scope.cancel()

        async with anyio.create_task_group() as tg:
            tg.start_soon(open_)
            tg.start_soon(watch)
        if left:
            await _close(opened, CloseCode.GOING_AWAY)
            return None
        if error is not None:
            raise error
        return opened

    async def _open(self, conn: HTTPConnection) -> ClientConnection:
        """Open the upstream socket. Raises InvalidStatus (the upstream refused
        the upgrade) or UpstreamUnreachable / UpstreamTimeout."""
        service = self._service
        t = service.timeouts
        url, _target = _upstream_target(service, self._path, conn)
        scheme, rest = url.split(":", 1)
        offered = [
            p.strip()
            for v in conn.headers.getlist("sec-websocket-protocol")
            for p in v.split(",")
            if p.strip()
        ]
        headers = [
            (k.decode("latin-1"), v.decode("latin-1"))
            for k, v in _request_headers(conn, service, self._trusted_proxies)
            if k.lower() not in _HANDSHAKE_HEADERS
        ]
        if self._ready is not None:
            await self._ready(t.connect_s)
        # A pinned CA (`tls_ca`) for wss; otherwise the system's.
        tls = {"ssl": self._ssl} if self._ssl is not None and scheme == "https" else {}
        try:
            return await _connect(
                _WS_SCHEME[scheme] + ":" + rest,
                **tls,
                additional_headers=headers,
                subprotocols=offered or None,
                # The client's own User-Agent (and Origin) are in `headers`.
                user_agent_header=None,
                # Like the HTTP client's trust_env=False: no proxy from env.
                proxy=None,
                # A ready upstream answers the handshake like any request.
                open_timeout=t.connect_s + t.read_s if t.read_s else None,
                close_timeout=CLOSE_TIMEOUT_S,
                max_size=MAX_MESSAGE_BYTES,
                max_queue=MAX_QUEUE,
            )
        except InvalidStatus:
            raise
        except TimeoutError as e:
            raise UpstreamTimeout(f"{service.id}: upstream handshake timed out") from e
        except (OSError, InvalidHandshake) as e:
            raise _unreachable(service, e) from e

    async def _relay(
        self, upstream: ClientConnection, receive: Receive, send: Send
    ) -> None:
        """Pump both directions until one side ends, then close the other."""
        client_code: int | None = None  # set when the client side ended first
        client_reason = ""
        stalled = False  # the upstream stopped taking messages
        write_s = self._service.timeouts.read_s  # None: no limit

        async def client_to_upstream(scope: anyio.CancelScope) -> None:
            nonlocal client_code, client_reason, stalled
            while True:
                message = await receive()
                if message["type"] == "websocket.disconnect":
                    client_code = message.get("code", CloseCode.NO_STATUS_RCVD)
                    client_reason = message.get("reason") or ""
                    break
                if message["type"] != "websocket.receive":
                    continue
                text = message.get("text")
                try:
                    # While blocked here nobody reads `receive()`: the bound
                    # keeps a client that left from waiting on the upstream.
                    with anyio.fail_after(write_s) if write_s else nullcontext():
                        await upstream.send(
                            text if text is not None else message["bytes"]
                        )
                except ConnectionClosed:
                    break  # the other direction reports the upstream close
                except TimeoutError:
                    stalled = True
                    break
            scope.cancel()

        async def upstream_to_client(scope: anyio.CancelScope) -> None:
            nonlocal client_code
            try:
                async for data in upstream:
                    key = "text" if isinstance(data, str) else "bytes"
                    await send({"type": "websocket.send", key: data})
            except ConnectionClosed:
                pass  # inspected below
            except (OSError, RuntimeError):
                # Client gone mid-send: uvicorn's ClientDisconnected, or
                # RuntimeError when it closed the socket just before.
                client_code = CloseCode.ABNORMAL_CLOSURE
            scope.cancel()

        async with anyio.create_task_group() as tg:
            self._relay_scope = tg.cancel_scope
            if self._cut:
                tg.cancel_scope.cancel()
            tg.start_soon(client_to_upstream, tg.cancel_scope)
            tg.start_soon(upstream_to_client, tg.cancel_scope)
        self._relay_scope = None

        if self._cut:
            # Hestia is stopping the service (forced): both sides are told.
            reason = "service stopping"
            await _close(upstream, CloseCode.GOING_AWAY, reason)
            try:
                await send(
                    {
                        "type": "websocket.close",
                        "code": CloseCode.GOING_AWAY,
                        "reason": reason,
                    }
                )
            except (OSError, RuntimeError):
                pass
            return

        if client_code is not None:
            code = _to_upstream_code(client_code)
            await _close(upstream, code, client_reason if code == client_code else "")
            return
        # The upstream ended the session: pass its close on to the client.
        await _close(upstream, CloseCode.GOING_AWAY)
        rcvd = upstream.protocol.close_rcvd
        if stalled:
            code, reason = CloseCode.BAD_GATEWAY, "upstream stopped reading"
            self._error_kind = "upstream_timeout"
        elif rcvd is not None and _sendable(rcvd.code):
            code, reason = rcvd.code, rcvd.reason
        elif rcvd is not None:  # 1005: closed without a code
            code, reason = CloseCode.NORMAL_CLOSURE, ""
        else:  # no close frame: the upstream connection broke
            code, reason = CloseCode.BAD_GATEWAY, "upstream connection lost"
            self._error_kind = "upstream_stream_error"
        try:
            await send({"type": "websocket.close", "code": code, "reason": reason})
        except (OSError, RuntimeError):
            pass  # the client left at the same time


async def _close(
    upstream: ClientConnection | None, code: int, reason: str = ""
) -> None:
    # Shield: on forced shutdown we're inside a cancelled scope. Bounded twice:
    # `close_timeout` inside websockets, and this deadline around it.
    if upstream is None:
        return
    with anyio.CancelScope(shield=True), anyio.move_on_after(CLOSE_TIMEOUT_S + 1):
        await upstream.close(code, reason)
    # Done after a clean close; drops the connection if the deadline hit.
    upstream.transport.abort()
