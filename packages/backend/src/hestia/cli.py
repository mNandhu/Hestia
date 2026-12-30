"""Gateway commands for serving, validating config, and exporting the API schema."""

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from pydantic import ValidationError

from hestia.core.config import Settings
from hestia.services.command_runner import CommandRunner
from hestia.services.driver_command import CommandDriver
from hestia.services.registry import Registry, RegistryError, port_issues
from hestia.services.service_instance import command_problems

_log = logging.getLogger("hestia.ports")


def _check(settings: Settings, registry: Registry) -> int:
    runner = CommandRunner(settings.max_commands)
    cwd = settings.config_path.parent
    ok = []
    failed = False
    port_problems = port_issues(registry.all(), _reserved(settings, settings.port))
    for service in registry.all():
        problems = (
            command_problems(CommandDriver(lambda s=service: s, runner, cwd=cwd))
            if service.has_driver
            else ()
        )
        port_issue = port_problems.get(service.id)
        if problems or port_issue:
            failed = True
            for problem in problems:
                hint = f" — hint: {problem.hint}" if problem.hint else ""
                print(
                    f"service {service.id!r}: {problem.purpose}: {problem.message}{hint}",
                    file=sys.stderr,
                )
            if port_issue:
                print(f"service {service.id!r}: port: {port_issue}", file=sys.stderr)
        else:
            ok.append(service.id)
    if failed:
        for service_id in ok:
            print(f"service {service_id!r}: ok")
        return 1
    ids = ", ".join(ok) or "(none)"
    print(f"{settings.config_path}: ok — services: {ids}")
    if error := settings.api_key_error():
        print(f"hestia: warning: {error}; hestia serve won't start", file=sys.stderr)
    elif warning := settings.api_key_warning():
        print(f"hestia: warning: {warning}", file=sys.stderr)
    return 0


def _reserved(settings: Settings, proxy_port: int) -> dict[int, str]:
    """Hestia's own listeners, which no service `port:` may take (D32)."""
    return {settings.admin_port: "the dashboard", proxy_port: "the proxy"}


def _openapi(output: Path, *, check: bool) -> int:
    from hestia.main import create_app

    # Construct Settings with its declared defaults, bypassing env and dotenv.
    admin = create_app(Settings.model_construct(), Registry([])).state.admin
    schema = json.dumps(admin.openapi(), indent=2, sort_keys=True) + "\n"
    data = schema.encode("utf-8")
    try:
        if not check:
            output.write_bytes(data)
            return 0
        if output.read_bytes() == data:
            return 0
    except FileNotFoundError as e:
        if not check:
            print(f"hestia: {e}", file=sys.stderr)
            return 1
    except OSError as e:
        print(f"hestia: {e}", file=sys.stderr)
        return 1
    print(
        f"hestia: {output} is stale or missing. Run hestia openapi to regenerate it.",
        file=sys.stderr,
    )
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hestia")
    sub = parser.add_subparsers(dest="cmd")
    serve = sub.add_parser("serve", help="run the gateway (default)")
    serve.add_argument("--host")
    serve.add_argument("--port", type=int, help="proxy port")
    serve.add_argument("--admin-port", type=int, help="dashboard and API port")
    sub.add_parser("check", help="validate the registry file and exit")
    openapi = sub.add_parser("openapi", help="export the management API schema")
    openapi.add_argument(
        "--check", action="store_true", help="check the schema is current"
    )
    openapi.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "openapi.json",
    )
    args = parser.parse_args(argv)
    if args.cmd == "openapi":
        return _openapi(args.output, check=args.check)

    try:
        settings = Settings()
    except ValidationError as e:
        for err in e.errors():
            name = "HESTIA_" + ".".join(str(p) for p in err["loc"]).upper()
            print(f"hestia: {name}: {err['msg']}", file=sys.stderr)
        return 2
    try:
        registry = Registry.load(settings.config_path)
    except RegistryError as e:
        print(f"hestia: {e}", file=sys.stderr)
        return 2

    if args.cmd == "check":
        return _check(settings, registry)

    if error := settings.api_key_error():
        print(f"hestia: {error}", file=sys.stderr)
        return 2

    admin_port = getattr(args, "admin_port", None)
    if admin_port is not None:
        # In the settings, so the runtime reserves the port in use (D32).
        settings = settings.model_copy(update={"admin_port": admin_port})
    port = getattr(args, "port", None)
    proxy_port = settings.port if port is None else port
    # A service port on the dashboard's would take it first (D32): refuse.
    for sid, msg in port_issues(
        registry.all(), _reserved(settings, proxy_port)
    ).items():
        print(f"hestia: service {sid!r}: port: {msg}", file=sys.stderr)
        return 2

    from hestia.main import create_app

    app = create_app(settings, registry)
    if warning := settings.api_key_warning():
        print(f"hestia: warning: {warning}", file=sys.stderr)
    asyncio.run(
        serve_listeners(
            app,
            proxy=(getattr(args, "host", None) or settings.host, proxy_port),
            admin=(settings.admin_bind_host, settings.admin_port),
        )
    )
    return 0


async def serve_listeners(
    app, *, proxy: tuple[str, int], admin: tuple[str, int]
) -> None:
    """Both listeners in one event loop (D3). The proxy app owns the lifespan,
    so it starts first and stops last. The first SIGINT/SIGTERM closes both
    listening sockets (no new connections), stops the management server and
    lets its requests (a config write in progress) finish against a live
    runtime for up to its graceful timeout; proxied requests already running
    continue meanwhile. Then the proxy stops, waiting for those requests.

    The second signal forces it, once (later signals do nothing more): config
    writes are refused, every client connection on both listeners is aborted
    (nothing waits on a client that stopped reading) and every request is
    cancelled through its own AnyIO cancel scope. Unlike `Task.cancel()`, a
    scope cancellation never reaches into a shielded scope, so an upstream
    close in progress finishes before its lease is released. uvicorn still
    waits for the request tasks to end before the lifespan shutdown closes
    the runtime (no `force_exit`, which would skip it). Either server exiting
    (e.g. its port is taken) stops both."""
    import contextlib
    import signal

    import anyio
    import uvicorn

    signals = 0
    requests: set[anyio.CancelScope] = set()

    def cancellable(asgi):
        async def app_(scope, receive, send) -> None:
            if scope["type"] == "lifespan":
                await asgi(scope, receive, send)
                return
            with anyio.CancelScope() as request:
                if signals >= 2:  # its task first ran after the force
                    request.cancel()
                requests.add(request)
                try:
                    await asgi(scope, receive, send)
                finally:
                    requests.discard(request)

        return app_

    class _Server(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):
            yield  # handled below, for both servers at once

    def server(asgi, bind, lifespan, **kw):
        host, port = bind
        return _Server(
            uvicorn.Config(
                cancellable(asgi),
                host=host,
                port=port,
                lifespan=lifespan,
                log_config=None,
                access_log=False,
                **kw,
            )
        )

    # The proxy hop reads `X-Forwarded-*` itself, by `HESTIA_TRUSTED_PROXIES`
    # (proxy_stream); uvicorn must not rewrite the client address or scheme.
    proxy_srv = server(app, proxy, "on", proxy_headers=False)
    # Services' own ports (D32): like the proxy, on its host.
    ports = PortListeners(
        app, proxy[0], lambda asgi: server(asgi, proxy, "off", proxy_headers=False)
    )
    # Backstop: an SSE client that stopped reading can't hold shutdown forever.
    admin_srv = server(app.state.admin, admin, "off", timeout_graceful_shutdown=10)
    events = app.state.runtime.events

    def stop_listening() -> None:
        ports.stop_accepting()
        for s in (admin_srv, proxy_srv, *ports.servers()):
            for listener in getattr(s, "servers", ()):
                listener.close()
            for connection in list(s.server_state.connections):
                # Websockets are left to uvicorn's own shutdown (1012), once
                # the admin server is done: its websocket `shutdown()` can't
                # be called twice on a socket still flushing to a slow reader.
                if not _is_websocket(connection):
                    connection.shutdown()

    def force() -> None:
        app.state.runtime.closing = True
        # The proxy keeps running until the admin server is done (below), so
        # the lifespan shutdown never starts under a management request.
        admin_srv.should_exit = True
        # Aborted first, so the cancelled requests see a disconnected client
        # (uvicorn logs nothing for them) and no close waits on its buffer.
        for s in (admin_srv, proxy_srv, *ports.servers()):
            for connection in list(s.server_state.connections):
                connection.transport.abort()
        for request in list(requests):
            request.cancel()

    def on_signal() -> None:
        nonlocal signals
        signals += 1
        # SSE streams never end on their own: end them so the admin server's
        # graceful shutdown doesn't wait on them.
        events.close()
        if signals == 2:
            force()
        elif signals > 2:
            pass  # already forced: cancelling again could break a shield
        elif admin_task is None:  # still starting: nothing to drain
            admin_srv.should_exit = proxy_srv.should_exit = True
        else:
            # The proxy stops once the admin server is done (below), but
            # takes no new connections from now on.
            admin_srv.should_exit = True
            stop_listening()

    admin_task: asyncio.Task | None = None
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, on_signal)

    proxy_task = asyncio.create_task(proxy_srv.serve())
    while not proxy_srv.started and not proxy_task.done():
        await asyncio.sleep(0.05)
    if proxy_task.done() or proxy_srv.should_exit:
        # Failed to start, or stopped by a signal during startup: its
        # listener is already closed.
        await proxy_task
        return
    bound_socket = proxy_srv.servers[0].sockets[0]
    app.state.runtime.proxy_port = bound_socket.getsockname()[1]
    admin_task = asyncio.create_task(admin_srv.serve())
    while not admin_srv.started and not admin_task.done():
        await asyncio.sleep(0.05)
    # After the dashboard's listener: a port can't keep it from starting.
    if not admin_srv.should_exit and not admin_task.done():
        ports.follow()
    await asyncio.wait([proxy_task, admin_task], return_when=asyncio.FIRST_COMPLETED)
    events.close()
    admin_srv.should_exit = True
    await asyncio.gather(admin_task, return_exceptions=True)
    # Before the proxy: their requests need its lifespan (the runtime).
    await ports.aclose()
    proxy_srv.should_exit = True
    await proxy_task


class PortListeners:
    """The listeners of services with a `port:` (D32), kept in step with the
    registry: `follow()` opens the ports of the current one and then follows
    each config write. A port that can't be bound (taken by another process)
    is logged and tried again at the next write. A removed port stops taking
    connections at once; its open ones finish (or get 1012, for websockets)."""

    def __init__(self, app, host: str, make_server) -> None:
        self._app = app
        self._runtime = app.state.runtime
        self._host = host
        self._make_server = make_server
        self._open: dict[int, _PortServer] = {}
        self._closing: list[_PortServer] = []
        self._follower: asyncio.Task | None = None

    def servers(self) -> list:
        return [p.server for p in (*self._open.values(), *self._closing)]

    def follow(self) -> None:
        self._sync()

        async def follow() -> None:
            changed = self._runtime.registry_changed
            while True:
                await changed.wait()
                changed.clear()
                try:
                    self._sync()
                except Exception:
                    _log.exception("service ports: following the config failed")

        self._follower = asyncio.create_task(follow())

    def stop_accepting(self) -> None:
        """Shutdown's first step: no new connections on any service port, and
        no new ports."""
        if self._follower is not None:
            self._follower.cancel()
        for p in (*self._open.values(), *self._closing):
            p.stop_accepting()

    def _sync(self) -> None:
        wanted = {
            s.port: s.id for s in self._runtime.registry.all() if s.port is not None
        }
        self._closing = [p for p in self._closing if not p.task.done()]
        for port in [p for p in self._open if p not in wanted]:
            p = self._open.pop(port)
            # Its socket closes now, not at uvicorn's next tick: a write that
            # adds the port again right away can bind it.
            p.stop_accepting()
            self._closing.append(p)
            _log.info("port %d: closed (no service has it now)", port)
        for port, sid in wanted.items():
            if port in self._open:
                continue
            try:
                sockets = _bind(self._host, port)
            except OSError as e:
                _log.error("%s: can't listen on port %d: %s", sid, port, e)
                continue
            from hestia.api.service_port import service_port_app

            server = self._make_server(service_port_app(self._app, self._runtime, port))
            task = asyncio.create_task(server.serve(sockets=sockets))
            p = _PortServer(port, server, task, sockets)
            task.add_done_callback(lambda t, p=p: self._ended(p))
            self._open[port] = p
            _log.info("%s: listening on port %d", sid, port)

    def _ended(self, p: "_PortServer") -> None:
        if self._open.get(p.port) is p:
            del self._open[p.port]  # tried again at the next config write
        if p.closed_early or p.task.cancelled():
            return
        if (e := p.task.exception()) is not None:
            _log.error("port %d: listener failed: %r", p.port, e)

    async def aclose(self) -> None:
        self.stop_accepting()
        tasks = [p.task for p in (*self._open.values(), *self._closing)]
        await asyncio.gather(*tasks, return_exceptions=True)


class _PortServer:
    def __init__(self, port: int, server, task: asyncio.Task, sockets: list) -> None:
        self.port = port
        self.server = server
        self.task = task
        self.sockets = sockets
        # Stopped before uvicorn started on its sockets (its startup then
        # fails on them: expected, not logged).
        self.closed_early = False

    def stop_accepting(self) -> None:
        self.server.should_exit = True
        listeners = getattr(self.server, "servers", None)
        if listeners:
            for listener in listeners:
                listener.close()
        else:
            self.closed_early = True
            for sock in self.sockets:
                sock.close()


def _bind(host: str, port: int) -> list:
    """Every address `host` resolves to, as asyncio binds the proxy's."""
    import socket

    infos = socket.getaddrinfo(
        host or None, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE
    )
    sockets: list[socket.socket] = []
    try:
        for family, kind, proto, _, address in dict.fromkeys(infos):
            sock = socket.socket(family, kind, proto)
            sockets.append(sock)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind(address)
            sock.listen(2048)
            sock.setblocking(False)
    except OSError:
        for sock in sockets:
            sock.close()
        raise
    return sockets


def _is_websocket(connection: object) -> bool:
    # uvicorn's websocket protocols (sans-I/O, wsproto / legacy websockets).
    return hasattr(connection, "handshake_complete") or hasattr(
        connection, "handshake_completed_event"
    )


if __name__ == "__main__":
    raise SystemExit(main())
