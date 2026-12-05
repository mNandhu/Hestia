"""Observation, readiness and stop confirmation for one Service (D11, D18, D22).

An observation is tri-state: only a *definite* answer is `running` or
`stopped`. Connection refused means nothing is listening, so `stopped`;
timeouts, 5xx, DNS and routing errors prove nothing, so `unknown` (a tailnet
outage must not read as "stopped").
"""

import asyncio
import errno
import socket
import time
from urllib.parse import urlsplit

import httpx

from hestia.services.driver_base import (
    Driver,
    Observation,
    ObserveResult,
    ReadyResult,
)
from hestia.services.registry import Service

PROBE_TIMEOUT_S = 5.0
POLL_INTERVAL_S = 0.5

_MAX_CHAIN = 16


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


def is_refused(exc: BaseException, _depth: int = 0) -> bool:
    """True if `exc` was caused by a refused connection (nothing listening).

    httpx wraps the socket error twice (`httpx.ConnectError` -> `httpcore` ->
    `OSError`), and a name that resolves to several addresses (`localhost` ->
    ::1 and 127.0.0.1) surfaces as an exception group or a message-only
    `OSError`. DNS failures and unreachable hosts are *also* `ConnectError`, so
    the chain must be walked rather than the top type checked.
    """
    if _depth > _MAX_CHAIN:
        return False
    if isinstance(exc, BaseExceptionGroup):
        # Every attempt must have been refused; one timeout makes it uncertain.
        return all(is_refused(e, _depth + 1) for e in exc.exceptions)
    if isinstance(exc, ConnectionRefusedError) or (
        isinstance(exc, OSError) and exc.errno == errno.ECONNREFUSED
    ):
        return True
    # Only explicit links: `raise X from e` (httpx) and an exception passed as
    # an argument (httpcore wraps as `ConnectError(OSError(...))`). Never
    # `__context__`: it can be an unrelated refusal the caller was handling,
    # which would turn e.g. a reset of a running service into STOPPED.
    links = [exc.__cause__, *(a for a in exc.args if isinstance(a, BaseException))]
    return any(n is not None and is_refused(n, _depth + 1) for n in links)


def _describe(exc: BaseException) -> str:
    return f"{exc.__class__.__name__}: {exc}".rstrip(": ")


async def observe_http(
    client: httpx.AsyncClient, service: Service, timeout_s: float
) -> ObserveResult:
    """One GET to `health_path` (D18). Never raises, except on cancellation."""
    assert service.health_path is not None
    start = time.perf_counter()
    url = service.upstream_base + service.health_path
    try:
        # `timeout_s` is httpx's per-phase limit; the outer timeout bounds the
        # whole exchange so a server trickling bytes can't hold us past it.
        async with asyncio.timeout(timeout_s):
            # stream(): only the status line matters, never read the body.
            async with client.stream("GET", url, timeout=timeout_s) as r:
                code = r.status_code
    except TimeoutError:
        return _http_unknown(start, "timeout")
    except httpx.TimeoutException:
        return _http_unknown(start, "timeout")
    except httpx.HTTPError as e:
        if is_refused(e):
            return ObserveResult(
                Observation.STOPPED,
                "http",
                "connection refused",
                latency_ms=_ms(start),
            )
        return _http_unknown(start, _describe(e))
    except Exception as e:  # e.g. client already closed: uncertain, never raise
        return _http_unknown(start, _describe(e))
    ok = (
        code in service.health_ok_status
        if service.health_ok_status
        else 200 <= code < 300
    )
    return ObserveResult(
        Observation.RUNNING if ok else Observation.UNKNOWN,
        "http",
        None if ok else f"HTTP {code}",
        status_code=code,
        latency_ms=_ms(start),
    )


def _http_unknown(start: float, detail: str) -> ObserveResult:
    return ObserveResult(Observation.UNKNOWN, "http", detail, latency_ms=_ms(start))


def _host_port(service: Service) -> tuple[str, int]:
    parts = urlsplit(service.upstream_base)
    assert parts.hostname is not None
    port = (
        parts.port
        if parts.port is not None
        else (443 if parts.scheme == "https" else 80)
    )
    return parts.hostname, port


async def observe_tcp(service: Service, timeout_s: float) -> ObserveResult:
    """Can a TCP connection be opened to the upstream port? Never raises,
    except on cancellation."""
    start = time.perf_counter()
    host, port = _host_port(service)
    try:
        async with asyncio.timeout(timeout_s):
            await _connect_any(host, port)
    except TimeoutError:
        return _tcp_unknown(start, "timeout")
    except _AllRefused:
        return ObserveResult(
            Observation.STOPPED, "tcp", "connection refused", latency_ms=_ms(start)
        )
    except Exception as e:  # OSError (DNS etc.) or anything odd: uncertain
        return _tcp_unknown(start, _describe(e))
    return ObserveResult(Observation.RUNNING, "tcp", latency_ms=_ms(start))


class _AllRefused(Exception):
    pass


async def _connect_any(host: str, port: int) -> None:
    """Connect to any address that accepts, then close at once.

    All resolved addresses are tried concurrently, so a blackholed one (e.g. an
    unrouted IPv6 listed first) can't use up the budget before a reachable one
    is tried. Done per address (not `open_connection(host, ...)`) because a name
    with several addresses makes asyncio raise a message-only `OSError`, which
    would hide that every attempt was refused. Raises `_AllRefused` only when
    every address refused.
    """
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not infos:
        raise OSError("no addresses")

    async def attempt(family: int, addr: tuple) -> BaseException | None:
        try:
            _, writer = await asyncio.open_connection(addr[0], addr[1], family=family)
        except OSError as e:
            return e
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass  # connected is all we wanted to know
        return None

    tasks = [asyncio.ensure_future(attempt(f, a)) for f, _, _, _, a in infos]
    try:
        errors: list[BaseException] = []
        for fut in asyncio.as_completed(tasks):
            err = await fut
            if err is None:
                return
            errors.append(err)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    if all(isinstance(e, ConnectionRefusedError) for e in errors):
        raise _AllRefused
    raise next(e for e in errors if not isinstance(e, ConnectionRefusedError))


def _tcp_unknown(start: float, detail: str) -> ObserveResult:
    return ObserveResult(Observation.UNKNOWN, "tcp", detail, latency_ms=_ms(start))


async def observe_endpoint(
    client: httpx.AsyncClient, service: Service, timeout_s: float
) -> ObserveResult:
    """HTTP if the service has a health_path, else TCP (no `status` command)."""
    if service.health_path is not None:
        return await observe_http(client, service, timeout_s)
    return await observe_tcp(service, timeout_s)


class ServiceHealth:
    """Implements `HealthCheck` for one Service."""

    def __init__(
        self,
        service: Service,
        client: httpx.AsyncClient,
        driver: Driver,
        *,
        poll_interval_s: float = POLL_INTERVAL_S,
        probe_timeout_s: float = PROBE_TIMEOUT_S,
    ):
        self._service = service
        self._client = client
        self._driver = driver
        self._poll_interval_s = poll_interval_s
        self._probe_timeout_s = probe_timeout_s

    def rebind(self, service: Service) -> None:
        """Use an edited definition with the same lifecycle key (D19)."""
        self._service = service

    async def observe(self) -> ObserveResult:
        return await self._observe(self._probe_timeout_s)

    async def _observe(self, timeout_s: float) -> ObserveResult:
        # `status` wins when there is one: it sees what a probe can't (tmux).
        # It bounds itself (command_timeout_s) and never raises.
        status = await self._driver.status()
        if status is not None:
            return status
        return await observe_endpoint(self._client, self._service, timeout_s)

    async def _observe_ready_source(self, timeout_s: float) -> ObserveResult:
        """The observation that readiness mode asks for (D22)."""
        mode = self._service.readiness_mode
        if mode == "http":
            return await observe_http(self._client, self._service, timeout_s)
        if mode == "tcp":
            return await observe_tcp(self._service, timeout_s)
        status = await self._driver.status()
        if status is not None:
            return status
        return ObserveResult(Observation.UNKNOWN, "status", "no status command")

    async def wait_ready(self, deadline: float) -> ReadyResult:
        if self._service.readiness_mode == "none":
            return ReadyResult(ok=True, assumed=True)
        last: ObserveResult | None = None
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return ReadyResult(ok=False, last=last)
            # Clip the attempt so a slow probe can't overshoot the deadline.
            # (A `status` command runs under its own command_timeout_s.)
            attempt = min(self._probe_timeout_s, remaining)
            try:
                async with asyncio.timeout(remaining):
                    last = await self._observe_ready_source(attempt)
            except TimeoutError:
                return ReadyResult(ok=False, last=last)
            if last.state is Observation.RUNNING:
                return ReadyResult(ok=True, last=last)
            await _sleep_until(deadline, self._poll_interval_s)

    async def confirm_stopped(self, timeout_s: float) -> ObserveResult:
        deadline = time.monotonic() + timeout_s
        last: ObserveResult | None = None
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 and last is not None:
                return last
            try:
                async with asyncio.timeout(max(remaining, 0.001)):
                    last = await self._observe(
                        min(self._probe_timeout_s, max(remaining, 0.001))
                    )
            except TimeoutError:
                if last is not None:
                    return last
                source = "http" if self._service.health_path else "tcp"
                return ObserveResult(Observation.UNKNOWN, source, "timeout")
            if last.state is Observation.STOPPED:
                return last
            await _sleep_until(deadline, self._poll_interval_s)


async def _sleep_until(deadline: float, interval_s: float) -> None:
    await asyncio.sleep(max(0.0, min(interval_s, deadline - time.monotonic())))
