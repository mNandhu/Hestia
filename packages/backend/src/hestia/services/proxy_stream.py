"""Transparent reverse proxy: admit one request to a Service, forward it, and
stream the reply back.

Invariants:
- Bodies are never buffered in either direction (LLM tokens / SSE must flow as
  produced), and the request body is not read before admission (D21).
- Every admitted request holds a lifecycle `Lease` until the upstream response
  is closed, and releases it exactly once however the exchange ends (D17).
- Transport failures become UpstreamUnreachable / UpstreamTimeout before any byte is
  sent; failures mid-stream abort the client connection (never a silent truncation).

Admission, forwarding and relaying all run inside `ProxyResponse.__call__`, so
one frame owns the lease from grant to release. Starlette can drop a
`StreamingResponse` without ever iterating its body (a disconnect noticed before
the first chunk), so cleanup can't live only in the body generator.
"""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from ipaddress import IPv6Address, ip_address
from itertools import islice
from time import perf_counter
from urllib.parse import quote, unquote_to_bytes, urlsplit, urlunsplit

import anyio
import httpx
from starlette.requests import ClientDisconnect, HTTPConnection, Request
from starlette.responses import Response, StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from hestia.core.config import PROXY_PREFIX, IPNetwork
from hestia.core.http import has_request_body
from hestia.services.lifecycle_service import (
    AdmissionError,
    Lease,
    LifecycleState,
    ServiceLifecycle,
)
from hestia.services.registry import Service
from hestia.services.session_tokens import SESSION_COOKIE_NAMES

log = logging.getLogger(__name__)

# Set by `api/service_port.py` on a request to a service's own port (D32).
PORT_SCOPE_KEY = "hestia.service_port"

# RFC 9110 §7.6.1 connection-specific headers.
HOP_BY_HOP = frozenset(
    {
        b"connection",
        b"keep-alive",
        b"proxy-authenticate",
        b"proxy-authorization",
        b"proxy-connection",
        b"te",
        b"trailer",
        b"transfer-encoding",
        b"upgrade",
    }
)
# Hestia sets these itself; a client's values must never reach the upstream.
# `Forwarded` (RFC 7239) and `X-Forwarded-Port` are dropped, not rewritten;
# `_request_headers` rebuilds the others.
_REPLACED_REQUEST_HEADERS = frozenset(
    {
        b"host",
        b"forwarded",
        b"x-forwarded-for",
        b"x-forwarded-proto",
        b"x-forwarded-host",
        b"x-forwarded-port",
        b"x-forwarded-prefix",
    }
)
_HTTP_SCHEME = {"ws": "http", "wss": "https"}
_RAW_PATH_BYTE = re.compile(rb"%[0-9a-fA-F]{2}|.", re.DOTALL)


class UpstreamError(Exception):
    kind = "upstream_error"
    status_code = 502


class UpstreamUnreachable(UpstreamError):
    kind = "upstream_unreachable"
    status_code = 502


class UpstreamTimeout(UpstreamError):
    kind = "upstream_timeout"
    status_code = 504


ErrorRenderer = Callable[[AdmissionError | UpstreamError], Response]
# Waits (bounded) until the upstream can be dialled: a tunnel's local end (D30).
UpstreamReady = Callable[[float], Awaitable[None]]
RequestRecorder = Callable[[int, str | None, float], None]


def strip_hop_by_hop(raw: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """Drop hop-by-hop headers and any header the Connection header names."""
    named = {
        token.strip().lower()
        for k, v in raw
        if k.lower() == b"connection"
        for token in v.split(b",")
    }
    drop = HOP_BY_HOP | named
    return [(k, v) for k, v in raw if k.lower() not in drop]


_SESSION_COOKIES = frozenset(n.encode() for n in SESSION_COOKIE_NAMES)


def _cookie_name(pair: bytes) -> bytes:
    return pair.split(b"=", 1)[0].strip()


def strip_session_cookies(
    raw: list[tuple[bytes, bytes]], header: bytes
) -> list[tuple[bytes, bytes]]:
    """Keep Hestia's dashboard session away from upstreams (D26): cookies
    ignore ports, so the browser sends it to the proxy listener too. On the
    way in drop it from `Cookie`; on the way out drop any upstream
    `Set-Cookie` that would overwrite it."""
    out = []
    for k, v in raw:
        if k.lower() != header:
            out.append((k, v))
        elif header == b"cookie":
            kept = [
                p
                for p in v.split(b";")
                if p.strip() and _cookie_name(p) not in _SESSION_COOKIES
            ]
            if kept:
                out.append((k, b";".join(kept).strip()))
        elif _cookie_name(v.split(b";", 1)[0]) not in _SESSION_COOKIES:
            out.append((k, v))
    return out


def _is_trusted(host: str | None, trusted: Sequence[IPNetwork]) -> bool:
    if not host or not trusted:
        return False
    try:
        ip = ip_address(host)
    except ValueError:
        return False  # not an address (e.g. a unix socket path)
    if isinstance(ip, IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return any(ip.version == net.version and ip in net for net in trusted)


def _joined(request: HTTPConnection, name: str) -> str:
    return ", ".join(v for v in request.headers.getlist(name) if v.strip())


def _last(request: HTTPConnection, name: str) -> str:
    """The entry nearest the trusted hop, for single-valued headers."""
    values = [v.strip() for v in _joined(request, name).split(",")]
    return next((v for v in reversed(values) if v), "")


def client_host(request: HTTPConnection, trusted: Sequence[IPNetwork] = ()) -> str:
    """The host (and port) the client asked for: `Host`, or from a trusted
    peer its `X-Forwarded-Host` (D28)."""
    peer = request.client.host if request.client else None
    forwarded = _last(request, "x-forwarded-host") if _is_trusted(peer, trusted) else ""
    return forwarded or request.headers.get("host", "")


def _request_headers(
    request: HTTPConnection, service: Service, trusted: Sequence[IPNetwork] = ()
) -> list[tuple[bytes, bytes]]:
    """Upstream request headers. From a peer outside `trusted` (the default),
    incoming `X-Forwarded-*` values are ignored: anyone can send them. A trusted
    peer's chain is extended with the peer, and its proto and host are kept.
    A websocket handshake reports `http`/`https`, as an HTTP request would."""
    headers = [
        (k, v)
        for k, v in strip_session_cookies(
            strip_hop_by_hop(request.headers.raw), b"cookie"
        )
        # Some upstream servers (WSGI/CGI) read `_` as `-`, so
        # `X_Forwarded_For` would reach them as the real header.
        if k.lower().replace(b"_", b"-") not in _REPLACED_REQUEST_HEADERS
    ]
    peer = request.client.host if request.client else None
    believe = _is_trusted(peer, trusted)
    chain = _joined(request, "x-forwarded-for") if believe else ""
    xff = ", ".join(p for p in (chain, peer) if p)
    if xff:
        headers.append((b"x-forwarded-for", xff.encode("latin-1")))
    proto = (_last(request, "x-forwarded-proto") if believe else "") or (
        _HTTP_SCHEME.get(request.url.scheme, request.url.scheme)
    )
    host = client_host(request, trusted)
    headers += [
        (b"x-forwarded-proto", proto.encode("latin-1")),
        (b"x-forwarded-host", host.encode("latin-1")),
    ]
    # None on a service's own port (D32) or host name (D35): it's at the root.
    if PORT_SCOPE_KEY not in request.scope:
        prefix = f"{PROXY_PREFIX}/{service.id}"
        headers.append((b"x-forwarded-prefix", prefix.encode("latin-1")))
    if service.rewrite_origin:
        headers = _rewrite_origin(headers, f"{proto}://{host}", service.upstream_base)
    return headers


def _origin_key(origin: str) -> tuple[str, str, int | None] | None:
    try:
        parts = urlsplit(origin.strip().lower())
        port = parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    except ValueError:
        return None
    if not parts.scheme or not parts.hostname:
        return None
    return parts.scheme, parts.hostname, port


def _rewrite_origin(
    headers: list[tuple[bytes, bytes]], public: str, upstream_base: str
) -> list[tuple[bytes, bytes]]:
    """`rewrite_origin` (D30): an `Origin` that is Hestia's own (the page came
    from this proxy) becomes the upstream's, so an app comparing `Origin`
    with `Host` sees a same-origin request. Any other `Origin` (cross-site,
    `null`) is left as is, for the app to refuse."""
    base = urlsplit(upstream_base)
    upstream = f"{base.scheme}://{base.netloc}".encode("latin-1")
    own = _origin_key(public)
    return [
        (k, upstream)
        if k.lower() == b"origin"
        and own is not None
        and _origin_key(v.decode("latin-1")) == own
        else (k, v)
        for k, v in headers
    ]


def _raw_path_suffix(request: HTTPConnection, path: str) -> str:
    if not path:
        return ""
    raw_path = request.scope.get("raw_path")
    if raw_path:
        # The router captured the decoded suffix. Locate its start in the raw
        # path by counting bytes in the prefix, where an escape takes one byte.
        decoded_path = request.scope["path"]
        prefix = decoded_path[: len(decoded_path) - len(path)].encode()
        last = next(
            islice(_RAW_PATH_BYTE.finditer(raw_path), len(prefix) - 1, None), None
        )
        if last is not None and unquote_to_bytes(raw_path[: last.end()]) == prefix:
            return raw_path[last.end() :].decode("ascii")
    # ASGI servers may omit raw_path. Escape the decoded path in that case.
    return quote(path, safe="/:@!$&'()*+,;=")


def _upstream_target(
    service: Service, path: str, request: HTTPConnection
) -> tuple[str, bytes]:
    base = urlsplit(service.upstream_base)
    origin = urlunsplit((base.scheme, base.netloc, "", "", ""))
    upstream_path = f"{base.path}/{_raw_path_suffix(request, path)}"
    query = request.scope["query_string"].decode("ascii")
    # Not urlunsplit: with no netloc it turns a leading "//x" into "////x".
    target = f"{upstream_path}?{query}" if query else upstream_path
    return origin + target, target.encode("ascii")


class ProxyResponse(Response):
    """A lazy response: nothing happens until the server calls it. If it is
    never called, no lease was taken; once called, the lease is released and the
    upstream closed on every path out of `__call__`."""

    def __init__(
        self,
        lifecycle: ServiceLifecycle,
        client: httpx.AsyncClient,
        service: Service,
        path: str,
        request: Request,
        render_error: ErrorRenderer,
        *,
        record_request: RequestRecorder | None = None,
        trusted_proxies: Sequence[IPNetwork] = (),
        ready: UpstreamReady | None = None,
    ):
        self.background = None  # FastAPI may set it; nothing here schedules any
        self._lifecycle = lifecycle
        self._client = client
        self._ready = ready
        self._service = service
        self._path = path
        self._request = request
        self._render_error = render_error
        self._record_request = record_request
        self._trusted_proxies = trusted_proxies

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = perf_counter()
        status = 0
        completed = False
        error_kind = None

        async def observe_send(message: Message) -> None:
            nonlocal status, completed
            try:
                await send(message)
            except OSError as e:
                raise ClientDisconnect() from e
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                completed = not message.get("more_body", False)

        def render_error(error: AdmissionError | UpstreamError) -> Response:
            nonlocal error_kind
            error_kind = error.kind
            return self._render_error(error)

        try:
            await self._forward(scope, receive, observe_send, render_error)
        except ClientDisconnect:
            error_kind = "client_closed"
            raise
        except httpx.TransportError:
            error_kind = "upstream_stream_error" if status else "internal_error"
            raise
        except Exception:
            error_kind = "internal_error"
            raise
        except BaseException:
            # Cancelled (e.g. shutdown mid-request): the client got no clean end.
            error_kind = error_kind or "client_closed"
            raise
        else:
            if not completed:
                # Admission or Starlette's disconnect watcher returned early.
                error_kind = "client_closed"
        finally:
            if self._record_request is not None:
                try:
                    self._record_request(status, error_kind, perf_counter() - started)
                except Exception:
                    # Metrics must never turn a served request into an error.
                    log.exception("recording metrics for %s failed", self._service.id)

    async def _forward(
        self, scope: Scope, receive: Receive, send: Send, render_error: ErrorRenderer
    ) -> None:
        try:
            lease = await admit(self._lifecycle, self._request, receive)
        except AdmissionError as e:
            await render_error(e)(scope, receive, send)
            return
        if lease is None:
            return  # client left while waiting for a start; nobody to answer
        with lease:  # released on any exit, cancellation included
            try:
                if self._ready is not None:
                    await self._ready(self._service.timeouts.connect_s)
                upstream = await open_upstream(
                    self._client,
                    self._service,
                    self._path,
                    self._request,
                    self._trusted_proxies,
                )
            except UpstreamError as e:
                lease.release()
                await render_error(e)(scope, receive, send)
                return
            try:
                response = StreamingResponse(
                    _relay(upstream, self._service.id, lease),
                    status_code=upstream.status_code,
                )
                # Raw list keeps repeated headers (Set-Cookie) and the upstream's own
                # content-length / content-encoding, which match the raw bytes we relay.
                response.raw_headers = strip_session_cookies(
                    strip_hop_by_hop(upstream.headers.raw), b"set-cookie"
                )
                await response(scope, receive, send)
            finally:
                # Also covers a body generator that was never started. Close
                # first: the service isn't idle until the upstream hop is gone.
                try:
                    await _close(upstream)
                finally:
                    lease.release()


async def admit(
    lifecycle: ServiceLifecycle, request: HTTPConnection, receive: Receive
) -> Lease | None:
    """Take a lease, waiting for a start if needed. Returns None if the client
    disconnected first, so its waiter slot is freed (D21). Raises AdmissionError.

    Servers don't cancel a handler when its client leaves; only `receive()` says
    so. Watching it is only safe for bodyless requests: with a body, `receive()`
    would read the body before admission. Those wait out the start (bounded by
    `start_timeout_s`) even if the client has gone.
    """
    if (
        not lifecycle.manages_lifecycle
        or lifecycle.state is LifecycleState.READY
        or has_request_body(request.headers)
    ):
        # Fast path: granted (or refused) without waiting in the common case.
        return await lifecycle.acquire()
    acquiring = asyncio.ensure_future(lifecycle.acquire())
    watcher = asyncio.ensure_future(_until_disconnect(receive))
    try:
        await asyncio.wait([acquiring, watcher], return_when=asyncio.FIRST_COMPLETED)
    except BaseException:
        watcher.cancel()
        _abandon(acquiring)
        raise
    # Both may finish in the same loop turn: a disconnect already seen wins,
    # so an abandoned request is never forwarded.
    disconnected = watcher.done()
    watcher.cancel()
    if acquiring.done() and not disconnected:
        return acquiring.result()
    _abandon(acquiring)  # frees the waiter slot (acquire's `finally`)
    log.info("%s: client left while waiting for start", lifecycle.service.id)
    return None


def _abandon(acquiring: asyncio.Future) -> None:
    """Cancel an acquire nobody will use; a lease it got anyway goes back."""
    acquiring.cancel()

    def release(task: asyncio.Future) -> None:
        if not task.cancelled() and task.exception() is None:
            task.result().release()

    # Also runs (soon) if the task is already done.
    acquiring.add_done_callback(release)


_DISCONNECT = frozenset({"http.disconnect", "websocket.disconnect"})


async def _until_disconnect(receive: Receive) -> None:
    # For a bodyless request the first message is an empty `http.request`;
    # the next one only comes when the client is gone. A websocket handshake
    # waiting to be accepted gets nothing but its disconnect (the caller has
    # read `websocket.connect`). A failing receive() also means there's no
    # client to answer.
    try:
        while (await receive())["type"] not in _DISCONNECT:
            pass
    except Exception as e:
        log.debug("receive() failed while waiting for admission: %r", e)


async def open_upstream(
    client: httpx.AsyncClient,
    service: Service,
    path: str,
    request: Request,
    trusted_proxies: Sequence[IPNetwork] = (),
) -> httpx.Response:
    """Send the request upstream and return the response with its body unread.
    Raises UpstreamUnreachable / UpstreamTimeout."""
    t = service.timeouts
    url, target = _upstream_target(service, path, request)
    upstream_req = client.build_request(
        request.method,
        url,
        headers=_request_headers(request, service, trusted_proxies),
        content=request.stream() if has_request_body(request.headers) else None,
        # HTTPX normalizes dot segments in the URL. HTTP Core's target
        # extension sends the original path and query on the upstream hop.
        extensions={"target": target},
        timeout=httpx.Timeout(
            connect=t.connect_s, read=t.read_s, write=t.read_s, pool=t.connect_s
        ),
    )
    try:
        return await client.send(upstream_req, stream=True)
    except httpx.TimeoutException as e:
        if not isinstance(e, httpx.ConnectTimeout):
            raise UpstreamTimeout(
                f"{service.id}: upstream timed out ({e.__class__.__name__})"
            ) from e
        raise _unreachable(service, e) from e
    except httpx.TransportError as e:
        raise _unreachable(service, e) from e


def _unreachable(service: Service, e: Exception) -> UpstreamUnreachable:
    return UpstreamUnreachable(
        f"{service.id}: cannot reach {service.upstream_base} ({e.__class__.__name__})"
    )


async def _relay(upstream: httpx.Response, service_id: str, lease: Lease):
    try:
        async for chunk in upstream.aiter_raw():
            yield chunk
    except httpx.TransportError as e:
        log.warning("%s: upstream stream broke mid-response: %r", service_id, e)
        raise
    finally:
        # Release as soon as the stream (and its upstream hop) ends, so the
        # idle clock starts here; never before the upstream is closed.
        try:
            await _close(upstream)
        finally:
            lease.release()


async def _close(upstream: httpx.Response) -> None:
    # Shield: on client disconnect we're inside a cancelled scope, and an
    # unshielded await here would be cancelled too, leaking the connection.
    # Idempotent (httpx skips an already-closed response).
    with anyio.CancelScope(shield=True):
        await upstream.aclose()
