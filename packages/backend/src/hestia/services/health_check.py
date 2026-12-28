"""Observation, readiness and stop confirmation for one Service (D11, D18, D22).

An observation is tri-state: only a *definite* answer is `running` or
`stopped`. Connection refused means nothing is listening, so `stopped`;
timeouts, 5xx, DNS and routing errors prove nothing, so `unknown` (a tailnet
outage must not read as "stopped").
"""

import asyncio
import errno
import logging
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from urllib.parse import urlsplit

import httpx

from hestia.services.command_runner import KILL_GRACE_S
from hestia.services.driver_base import (
    Assessment,
    Driver,
    Observation,
    ObservationSource,
    ObserveResult,
    ReadyResult,
)
from hestia.services.registry import Service
from hestia.services.service_nodes import NODE_LOOK_S

log = logging.getLogger(__name__)

PROBE_TIMEOUT_S = 5.0
POLL_INTERVAL_S = 0.5
# Unexpected observation errors: a traceback at most this often per service.
ERROR_LOG_INTERVAL_S = 600.0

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


class ProbeErrorLog:
    """Logs unexpected observation errors (bugs, not upstream trouble) with
    their traceback: the first, then at most one per `interval_s`, saying how
    many were left out. A readiness poll every 0.5 s must not flood the log.
    One per Service instance (`ServiceHealth.errors`)."""

    def __init__(
        self,
        interval_s: float = ERROR_LOG_INTERVAL_S,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._interval_s = interval_s
        self._clock = clock
        self._next_at: float | None = None
        self._skipped = 0

    def report(self, service_id: str, what: str, exc: BaseException) -> None:
        """Never raises (except on cancellation): a broken log handler or
        filter must not escape the probe that called it."""
        try:
            now = self._clock()
            if self._next_at is not None and now < self._next_at:
                self._skipped += 1
                return
            self._next_at = now + self._interval_s
            skipped, self._skipped = self._skipped, 0
            more = f" ({skipped} more since the last report)" if skipped else ""
            log.error(
                "%s: %s observation failed%s",
                service_id,
                what,
                more,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
        except Exception:
            pass


def _report(
    errors: ProbeErrorLog | None, service: Service, what: str, exc: BaseException
) -> None:
    (errors or ProbeErrorLog()).report(service.id, what, exc)


async def observe_http(
    client: httpx.AsyncClient,
    service: Service,
    timeout_s: float,
    errors: ProbeErrorLog | None = None,
) -> ObserveResult:
    """One GET to `health_path` (D18). Never raises, except on cancellation.
    Unexpected errors go to `errors` (default: logged every time)."""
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
    except Exception as e:
        # Never raise. A closed client (shutdown) is expected; anything else
        # is a bug, which must not pass silently as upstream uncertainty.
        if not client.is_closed:
            _report(errors, service, "HTTP", e)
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


async def observe_tcp(
    service: Service, timeout_s: float, errors: ProbeErrorLog | None = None
) -> ObserveResult:
    """Can a TCP connection be opened to the upstream port? Never raises,
    except on cancellation."""
    start = time.perf_counter()
    host, port = _host_port(service)
    try:
        async with asyncio.timeout(timeout_s):
            await _connect_any(host, port)
    except TimeoutError:
        return _tcp_unknown(start, "timeout", no_answer=True)
    except _AllRefused:
        return ObserveResult(
            Observation.STOPPED, "tcp", "connection refused", latency_ms=_ms(start)
        )
    except OSError as e:  # DNS, unreachable, reset...: uncertain
        no_route = e.errno in (errno.EHOSTUNREACH, errno.EHOSTDOWN)
        return _tcp_unknown(start, _describe(e), no_answer=no_route)
    except Exception as e:
        # Never raise, but a bug must not pass silently as uncertainty.
        _report(errors, service, "TCP", e)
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


def _tcp_unknown(
    start: float, detail: str, *, no_answer: bool = False
) -> ObserveResult:
    return ObserveResult(
        Observation.UNKNOWN,
        "tcp",
        detail,
        latency_ms=_ms(start),
        no_answer=no_answer,
    )


async def observe_endpoint(
    client: httpx.AsyncClient,
    service: Service,
    timeout_s: float,
    errors: ProbeErrorLog | None = None,
) -> ObserveResult:
    """HTTP if the service has a health_path, else TCP (no `status` command)."""
    if service.health_path is not None:
        return await observe_http(client, service, timeout_s, errors)
    return await observe_tcp(service, timeout_s, errors)


class ServiceHealth:
    """Implements `HealthCheck` for one Service.

    Two kinds of look (D18, D22):

    - Readiness: what the readiness mode asks. `http`: the health path,
      `tcp`: a connect to the upstream port, `command`: the status command.
      Only readiness makes a service ready. Mode `none` has no readiness look
      (it is assumed).
    - Liveness (`observe`): is the process up at all? The status command if
      there is one, else a TCP connect, never the HTTP health path (a service
      that is up may answer it with 404 or 503). Liveness never makes a service
      ready; it tells a service that is up but not ready (Hestia must clean it
      up) from one that is down, and confirms stops.

    `definition()` is the instance's current Service (D19), read at every
    look. A tuning edit (e.g. a new health path) can replace it while a look
    is in flight: every look notes the binding it started with (`binding()`,
    the instance's token for its current definition; by default the
    definition object itself) and looks again if it changed meanwhile, so a
    result from an old definition never decides anything, even if the edit
    was undone with the very same object (the caller applies it without
    yielding, so no edit can slip in after the check). `assess` does this for
    its readiness and liveness looks together."""

    def __init__(
        self,
        definition: Callable[[], Service],
        client: httpx.AsyncClient,
        driver: Driver,
        *,
        binding: Callable[[], object] | None = None,
        poll_interval_s: float = POLL_INTERVAL_S,
        probe_timeout_s: float = PROBE_TIMEOUT_S,
        errors: ProbeErrorLog | None = None,
        upstream_ready: Callable[[float], Awaitable[None]] | None = None,
        locate: Callable[[float], Awaitable[object]] | None = None,
    ):
        self._definition = definition
        # A tunnel's local end (D30): an HTTP look waits for it first, so a
        # look right after boot or a tunnel restart isn't "refused" by it.
        self._upstream_ready = upstream_ready
        # Finds the node it runs on (D40), by a deadline: an assessment asks
        # first, since nodes that share an address look the same from here.
        self._locate = locate
        self._binding = binding or definition
        self._client = client
        self._driver = driver
        self._poll_interval_s = poll_interval_s
        self._probe_timeout_s = probe_timeout_s
        self.errors = errors or ProbeErrorLog()

    @property
    def _service(self) -> Service:
        return self._definition()

    async def _current(
        self, look: Callable[[float], Awaitable[ObserveResult]], timeout_s: float
    ) -> ObserveResult:
        # Unbounded only under endless edits; each look bounds itself.
        while True:
            started_with = self._binding()
            result = await look(timeout_s)
            if self._binding() is started_with:
                return result

    # --- liveness ---

    async def observe(self) -> ObserveResult:
        """One liveness look (see the class docstring)."""
        return await self._current(self._liveness, self._probe_timeout_s)

    async def _liveness(
        self, timeout_s: float, deadline: float | None = None
    ) -> ObserveResult:
        # `status` wins when there is one: it sees what a probe can't (tmux).
        # It bounds itself (command_timeout_s, `deadline`) and never raises.
        seen = await self._driver.status(deadline)
        if seen is None:
            seen = await observe_tcp(self._service, timeout_s, self.errors)
        if seen.no_answer and self._service.wake_on_lan is not None:
            # Its machine sleeps when it isn't used (D38): no answer at all is
            # what "stopped" looks like, and a start wakes it.
            return replace(seen, state=Observation.STOPPED)
        return seen

    def _liveness_source(self) -> ObservationSource:
        return "status" if self._service.has_status else "tcp"

    # --- readiness ---

    async def _readiness(
        self, timeout_s: float, deadline: float | None = None
    ) -> ObserveResult:
        """The look readiness mode `http`, `tcp` or `command` asks for (D22)."""
        service = self._service
        mode = service.readiness_mode
        if mode == "http":
            if self._upstream_ready is not None:
                started = time.monotonic()
                await self._upstream_ready(timeout_s)
                timeout_s = max(0.001, timeout_s - (time.monotonic() - started))
            return await observe_http(self._client, service, timeout_s, self.errors)
        if mode == "tcp":
            return await observe_tcp(service, timeout_s, self.errors)
        status = await self._driver.status(deadline)
        if status is not None:
            return status
        return ObserveResult(Observation.UNKNOWN, "status", "no status command")

    def _readiness_source(self) -> ObservationSource | None:
        mode = self._service.readiness_mode
        if mode == "none":
            return None
        return "status" if mode == "command" else mode

    def _look_bound_s(self, source: ObservationSource) -> float:
        if source == "status":
            return self._service.command_timeout_s
        return self._probe_timeout_s

    def assess_budget_s(self) -> float:
        """How long one `assess` may take under the current definition: each
        look's own bound, added up. It covers waiting for a command slot, so
        a saturated command cap can't hold the caller (a start or stop
        operation) for longer."""
        sources = {self._liveness_source(), self._readiness_source()} - {None}
        looks = sum(self._look_bound_s(s) for s in sources if s is not None)
        return looks + (0.0 if self._locate is None else NODE_LOOK_S + KILL_GRACE_S)

    async def assess(self) -> Assessment:
        assumed = self._service.readiness_mode == "none"
        deadline = time.monotonic() + self.assess_budget_s()
        try:
            async with _timeout_at(deadline):
                while True:
                    started_with = self._binding()
                    if self._locate is not None:
                        await self._locate(deadline)
                    result = await self._assess_once(deadline)
                    if self._binding() is started_with:
                        return result
        except TimeoutError:
            return Assessment(
                ready=False,
                observation=ObserveResult(
                    Observation.UNKNOWN, self._liveness_source(), "timeout"
                ),
                assumed=assumed,
            )

    async def _assess_once(self, deadline: float) -> Assessment:
        def left() -> float:
            return max(0.001, min(self._probe_timeout_s, deadline - time.monotonic()))

        if self._service.readiness_mode == "none":
            alive = await self._liveness(left(), deadline)
            return Assessment(alive.state is Observation.RUNNING, alive, assumed=True)
        if self._service.driver in ("docker", "process"):
            # They know the state exactly: whatever answers at the upstream of
            # a container or process that is down isn't this service.
            alive = await self._liveness(left(), deadline)
            if alive.state is Observation.STOPPED:
                return Assessment(False, alive)
        ready = await self._readiness(left(), deadline)
        if ready.state is Observation.RUNNING:
            return Assessment(True, ready)
        if ready.source == self._liveness_source():
            return Assessment(False, ready)  # that look was the liveness look
        return Assessment(False, await self._liveness(left(), deadline))

    async def wait_ready(self, deadline: float) -> ReadyResult:
        if self._service.readiness_mode == "none":
            if time.monotonic() >= deadline:
                # The start command ran past the budget: a timed-out start,
                # which an assessment settles, not an assumption.
                return ReadyResult(ok=False)
            if (error := self._driver.exited()) is not None:
                return ReadyResult(ok=False, error=error)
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
                    last = await self._current(
                        lambda t: self._readiness(t, deadline), attempt
                    )
            except TimeoutError:
                return ReadyResult(ok=False, last=last)
            if last.state is Observation.RUNNING:
                return ReadyResult(ok=True, last=last)
            if (error := self._driver.exited()) is not None:
                return ReadyResult(ok=False, last=last, error=error)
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
                    last = await self._current(
                        lambda t: self._liveness(t, deadline),
                        min(self._probe_timeout_s, max(remaining, 0.001)),
                    )
            except TimeoutError:
                if last is not None:
                    return last
                return ObserveResult(
                    Observation.UNKNOWN, self._liveness_source(), "timeout"
                )
            if last.state is Observation.STOPPED:
                return last
            await _sleep_until(deadline, self._poll_interval_s)


def _timeout_at(deadline: float) -> asyncio.Timeout:
    """`asyncio.timeout_at` for a `time.monotonic()` deadline."""
    loop = asyncio.get_running_loop()
    return asyncio.timeout_at(loop.time() + (deadline - time.monotonic()))


async def _sleep_until(deadline: float, interval_s: float) -> None:
    await asyncio.sleep(max(0.0, min(interval_s, deadline - time.monotonic())))
