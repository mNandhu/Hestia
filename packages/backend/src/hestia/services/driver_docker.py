"""`driver: docker` (D36): start and stop a container through the Docker
Engine API, over its unix socket or plain TCP. The container must exist
already (`docker create`, Compose): Hestia never creates or removes one."""

import json
import logging
import time
from collections.abc import Callable
from urllib.parse import quote, urlsplit

import httpx

from hestia.core.http import upstream_client
from hestia.services.driver_base import (
    DriverDefaults,
    Observation,
    ObserveResult,
    OperationError,
)
from hestia.services.driver_command import CommandDriver
from hestia.services.driver_http import remaining_s, send
from hestia.services.registry import Service

log = logging.getLogger(__name__)

_STATES = {
    "running": Observation.RUNNING,
    # Up, holding its resources, but not serving: it needs a stop.
    "paused": Observation.RUNNING,
    "restarting": Observation.RUNNING,
    "created": Observation.STOPPED,
    "exited": Observation.STOPPED,
    "dead": Observation.STOPPED,
}
_MESSAGE_LIMIT = 500


def docker_client(docker_host: str) -> httpx.AsyncClient:
    parts = urlsplit(docker_host)
    if parts.scheme == "unix":
        client = upstream_client(httpx.AsyncHTTPTransport(uds=parts.path))
        client.base_url = httpx.URL("http://docker")
    else:
        client = upstream_client()
        client.base_url = httpx.URL(f"http://{parts.netloc}")
    return client


class DockerDriver(DriverDefaults):
    """`commands` runs the service's `idle_command`. The container and Engine
    are lifecycle-key fields, so the client is fixed for the driver's life."""

    def __init__(
        self,
        definition: Callable[[], Service],
        commands: CommandDriver,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._definition = definition
        self._commands = commands
        service = definition()
        assert service.container is not None
        self._path = f"/containers/{quote(service.container, safe='')}"
        self._client = client or docker_client(service.docker_host)

    async def start(self, deadline: float) -> None:
        await self._post("start", deadline)

    async def stop(self) -> None:
        # Docker sends the container's own stop signal and waits its own stop
        # timeout before SIGKILL; it answers once the container is down.
        await self._post("stop", None)

    async def _post(self, action: str, deadline: float | None) -> None:
        service = self._definition()
        r = await send(
            self._client,
            self._client.build_request("POST", f"{self._path}/{action}"),
            f"Docker {action} request",
            remaining_s(service.command_timeout_s, deadline),
        )
        if r.status_code in (204, 304):  # done, or already so
            return
        if r.status_code == 404:
            raise OperationError(
                "container_not_found",
                f"Docker has no container {service.container!r}",
                hint="create it first, e.g. with `docker compose create`",
            )
        # Docker's reason can name paths and settings: for the log only (D16).
        log.warning(
            "%s: Docker %s: HTTP %d: %s",
            service.id,
            action,
            r.status_code,
            _message(r),
        )
        raise OperationError(
            "request_failed",
            f"Docker answered the {action} request with HTTP {r.status_code}",
            hint="the Hestia log has Docker's message",
        )

    async def idle(self) -> None:
        await self._commands.idle()

    async def status(self, deadline: float | None = None) -> ObserveResult | None:
        service = self._definition()
        started = time.monotonic()

        def result(state: Observation, detail: str | None, **kw) -> ObserveResult:
            ms = (time.monotonic() - started) * 1000
            return ObserveResult(state, "status", detail, latency_ms=ms, **kw)

        try:
            r = await send(
                self._client,
                self._client.build_request("GET", f"{self._path}/json"),
                "Docker status request",
                remaining_s(service.command_timeout_s, deadline),
            )
        except OperationError as e:
            timed_out = isinstance(e.__cause__, httpx.ConnectTimeout)
            return result(Observation.UNKNOWN, str(e), no_answer=timed_out)
        if r.status_code == 404:
            return result(Observation.STOPPED, "no such container")
        try:
            state = r.json()["State"]["Status"] if r.status_code == 200 else None
        except (ValueError, KeyError, TypeError):
            state = None
        if not isinstance(state, str):
            return result(Observation.UNKNOWN, f"Docker: HTTP {r.status_code}")
        return result(_STATES.get(state, Observation.UNKNOWN), f"container {state}")

    async def aclose(self) -> None:
        await self._client.aclose()


def _message(r: httpx.Response) -> str:
    try:
        message = json.loads(r.content)["message"]
    except (ValueError, KeyError, TypeError):
        return "no message"
    return str(message)[:_MESSAGE_LIMIT]
