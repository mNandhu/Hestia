"""Gateway commands for serving, validating config, and exporting the API schema."""

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from hestia.core.config import Settings
from hestia.services.command_runner import CommandRunner
from hestia.services.driver_command import CommandDriver
from hestia.services.registry import Registry, RegistryError
from hestia.services.service_instance import command_problems


def _check(settings: Settings, registry: Registry) -> int:
    runner = CommandRunner(settings.max_commands)
    cwd = settings.config_path.parent
    ok = []
    failed = False
    for service in registry.all():
        problems = (
            command_problems(CommandDriver(lambda s=service: s, runner, cwd=cwd))
            if service.has_driver
            else ()
        )
        if problems:
            failed = True
            for problem in problems:
                hint = f" — hint: {problem.hint}" if problem.hint else ""
                print(
                    f"service {service.id!r}: {problem.purpose}: {problem.message}{hint}",
                    file=sys.stderr,
                )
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
    serve.add_argument("--port", type=int)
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

    import asyncio

    from hestia.main import create_app

    app = create_app(settings, registry)
    if warning := settings.api_key_warning():
        print(f"hestia: warning: {warning}", file=sys.stderr)
    port = getattr(args, "port", None)
    asyncio.run(
        serve_listeners(
            app,
            proxy=(
                getattr(args, "host", None) or settings.host,
                settings.port if port is None else port,
            ),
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
    import asyncio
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
    # Backstop: an SSE client that stopped reading can't hold shutdown forever.
    admin_srv = server(app.state.admin, admin, "off", timeout_graceful_shutdown=10)
    events = app.state.runtime.events

    def stop_listening() -> None:
        for s in (admin_srv, proxy_srv):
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
        for s in (admin_srv, proxy_srv):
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
    await asyncio.wait([proxy_task, admin_task], return_when=asyncio.FIRST_COMPLETED)
    events.close()
    admin_srv.should_exit = True
    await asyncio.gather(admin_task, return_exceptions=True)
    proxy_srv.should_exit = True
    await proxy_task


def _is_websocket(connection: object) -> bool:
    # uvicorn's websocket protocols (sans-I/O, wsproto / legacy websockets).
    return hasattr(connection, "handshake_complete") or hasattr(
        connection, "handshake_completed_event"
    )


if __name__ == "__main__":
    raise SystemExit(main())
