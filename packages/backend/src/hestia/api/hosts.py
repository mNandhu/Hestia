"""The proxy listeners' host names (D35), as pure ASGI middleware.

- `ServiceHosts`: with `HESTIA_SERVICE_DOMAIN=hestia.example`, a request for
  `comfyui.hestia.example` is served by the service `comfyui` at the root, like
  one on its own port (D32). Other names go on as usual.
- `HostAllowlist`: with `HESTIA_PUBLIC_HOSTS` set, a request under any other
  name is refused (421). A web page whose own name was made to resolve to
  Hestia's address (DNS rebinding) counts as same-origin in the browser and
  could read every proxied service; its requests still carry its name in
  `Host`. An IP address or `localhost` can't be such a name, so those pass.

Both also apply to the services' own ports, except that a port already says
which service is meant. The management listener has its own guard (D26).
"""

from ipaddress import ip_address

from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Receive, Scope, Send

from hestia.api.errors import error_response
from hestia.api.service_port import refuse, serve_at_root
from hestia.services.proxy_stream import PORT_SCOPE_KEY, client_host
from hestia.services.runtime import Runtime
from hestia.services.service_instance import ServiceInstance


def host_name(value: str) -> str:
    """`Host` without its port, in the form the settings use."""
    value = value.strip().lower()
    if value.startswith("["):
        return value[1:].partition("]")[0]
    return value.partition(":")[0].removesuffix(".")


def _is_address(name: str) -> bool:
    try:
        ip_address(name)
    except ValueError:
        return False
    return True


def service_for_host(runtime: Runtime, name: str) -> ServiceInstance | None:
    domain = runtime.settings.service_domain
    if domain is None or name in runtime.settings.public_hosts:
        return None
    sid, _, rest = name.partition(".")
    return runtime.instance(sid) if rest == domain else None


def _names(runtime: Runtime, scope: Scope) -> tuple[str, str]:
    """The name the client used and, behind a trusted proxy, the one that
    proxy used: they can differ, and both must be Hestia's."""
    conn = HTTPConnection(scope)
    seen = client_host(conn, runtime.settings.trusted_proxies)
    return (host_name(seen), host_name(conn.headers.get("host", "")))


class ServiceHosts:
    """Outermost, so the access log sees the mapped path (and its service)."""

    def __init__(self, app: ASGIApp, runtime: Runtime) -> None:
        self.app = app
        self.runtime = runtime

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] in ("http", "websocket")
            and self.runtime.settings.service_domain is not None
            and PORT_SCOPE_KEY not in scope
        ):
            name = _names(self.runtime, scope)[0]
            inst = service_for_host(self.runtime, name)
            if inst is not None:
                await serve_at_root(self.app, inst, name, scope, receive, send)
                return
        await self.app(scope, receive, send)


class HostAllowlist:
    def __init__(self, app: ASGIApp, runtime: Runtime) -> None:
        self.app = app
        self.runtime = runtime

    def _allowed(self, name: str) -> bool:
        return (
            name in self.runtime.settings.public_hosts
            or name == "localhost"
            or _is_address(name)
            or service_for_host(self.runtime, name) is not None
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] in ("http", "websocket")
            and self.runtime.settings.public_hosts
            and not all(map(self._allowed, _names(self.runtime, scope)))
        ):
            response = error_response(
                421,
                "unknown_host",
                "Hestia isn't served under this host name (HESTIA_PUBLIC_HOSTS)",
            )
            await refuse(response, scope, receive, send)
            return
        await self.app(scope, receive, send)
