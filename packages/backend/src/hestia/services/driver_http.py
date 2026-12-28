"""`driver: http` (D37): start and stop a service with configured requests,
e.g. a Proxmox VM, a Home Assistant webhook or another machine's API. Any 2xx
answer is a success. `status` stays an optional command."""

import asyncio
import os
import time
from collections.abc import Callable, Mapping

import httpx

from hestia.core.http import upstream_client
from hestia.services.driver_base import DriverDefaults, ObserveResult, OperationError
from hestia.services.driver_command import CommandDriver
from hestia.services.registry import ENV_PLACEHOLDER, HttpCall, Service, upstream_ssl

# An answer is read up to here: only its status matters.
_BODY_LIMIT = 1024 * 1024


def remaining_s(timeout_s: float, deadline: float | None) -> float:
    if deadline is None:
        return timeout_s
    return min(timeout_s, deadline - time.monotonic())


async def send(
    client: httpx.AsyncClient, request: httpx.Request, what: str, timeout_s: float
) -> httpx.Response:
    """The answer with its (bounded) body. Raises OperationError, whose message
    names neither the URL nor what the transport said: a URL can hold a secret.
    `spawned=False` when the request certainly wasn't sent."""
    if timeout_s <= 0:
        raise OperationError(
            "request_timeout", "no time left before the deadline", spawned=False
        )
    sent = False
    try:
        async with asyncio.timeout(timeout_s):
            # httpx's default is no limit here: `connect` keeps an unreachable
            # host apart from a slow answer.
            request.extensions["timeout"] = httpx.Timeout(
                timeout_s, connect=min(timeout_s, 10.0)
            ).as_dict()
            r = await client.send(request, stream=True)
            sent = True
            try:
                body = bytearray()
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > _BODY_LIMIT:
                        break
            finally:
                await r.aclose()
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        raise OperationError(
            "request_failed", f"{what}: could not connect", spawned=False
        ) from e
    except (TimeoutError, httpx.TimeoutException) as e:
        raise OperationError(
            "request_timeout", f"{what}: no answer within {timeout_s:.0f}s"
        ) from e
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as e:
        if sent:  # the status came; the rest of the body doesn't matter
            return httpx.Response(r.status_code)
        raise OperationError("request_failed", f"{what}: {e.__class__.__name__}") from e
    return httpx.Response(r.status_code, content=bytes(body))


class HttpDriver(DriverDefaults):
    """`commands` runs the service's `status` and `idle_command`. The requests
    and `env:` are lifecycle-key fields: fixed for the driver's life."""

    def __init__(
        self,
        definition: Callable[[], Service],
        commands: CommandDriver,
        *,
        environ: Mapping[str, str] = os.environ,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._definition = definition
        self._commands = commands
        service = definition()
        assert service.start_request is not None and service.stop_request is not None
        self._env = {name: environ[name] for name in service.env}
        self._calls = {
            purpose: (call, _client(call, transport))
            for purpose, call in (
                ("start", service.start_request),
                ("stop", service.stop_request),
            )
        }

    async def start(self, deadline: float) -> None:
        await self._call("start", deadline)

    async def stop(self) -> None:
        await self._call("stop", None)

    async def _call(self, purpose: str, deadline: float | None) -> None:
        call, client = self._calls[purpose]
        timeout_s = remaining_s(self._definition().command_timeout_s, deadline)
        try:
            request = client.build_request(
                call.method,
                self._fill(call.url),
                headers={k: self._fill(v) for k, v in call.headers.items()},
                content=None if call.body is None else self._fill(call.body),
            )
        except (httpx.InvalidURL, ValueError) as e:
            # What a variable's value made of it; never echo it.
            raise OperationError(
                "request_failed", f"{purpose} request is not valid", spawned=False
            ) from e
        r = await send(client, request, f"{purpose} request", timeout_s)
        if not 200 <= r.status_code < 300:
            raise OperationError(
                "request_failed",
                f"{purpose} request got HTTP {r.status_code}",
            )

    def _fill(self, text: str) -> str:
        return ENV_PLACEHOLDER.sub(lambda m: self._env[m[1]], text)

    async def idle(self) -> None:
        await self._commands.idle()

    async def status(self, deadline: float | None = None) -> ObserveResult | None:
        return await self._commands.status(deadline)

    async def aclose(self) -> None:
        for _, client in self._calls.values():
            await client.aclose()


def _client(
    call: HttpCall, transport: httpx.AsyncBaseTransport | None
) -> httpx.AsyncClient:
    if call.tls_ca is not None:
        return upstream_client(transport, verify=upstream_ssl(call.tls_ca))
    return upstream_client(transport)
