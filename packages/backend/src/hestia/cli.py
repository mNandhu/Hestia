"""Gateway commands for serving, validating config, and exporting the API schema."""

import argparse
import json
import sys
from pathlib import Path

from hestia.core.config import Settings
from hestia.services.command_runner import CommandRunner
from hestia.services.driver_command import CommandDriver
from hestia.services.registry import Registry, RegistryError


def _check(settings: Settings, registry: Registry) -> int:
    runner = CommandRunner(settings.max_commands)
    cwd = settings.config_path.parent
    ok = []
    failed = False
    for service in registry.all():
        missing = (
            CommandDriver(service, runner, cwd=cwd).missing_executables()
            if service.has_driver
            else []
        )
        if missing:
            failed = True
            for purpose, error in missing:
                print(
                    f"service {service.id!r}: {purpose}: {error} — hint: {error.hint}",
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

    settings = Settings()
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
    asyncio.run(
        serve_listeners(
            app,
            proxy=(
                getattr(args, "host", None) or settings.host,
                getattr(args, "port", None) or settings.port,
            ),
            admin=(settings.admin_bind_host, settings.admin_port),
        )
    )
    return 0


async def serve_listeners(
    app, *, proxy: tuple[str, int], admin: tuple[str, int]
) -> None:
    """Both listeners in one event loop (D3). The proxy app owns the lifespan,
    so it starts first and stops last; SIGINT/SIGTERM stop both (a second
    SIGINT forces). Either server exiting (e.g. its port is taken) stops both."""
    import asyncio
    import contextlib
    import signal

    import uvicorn

    class _Server(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):
            yield  # handled below, for both servers at once

    def server(asgi, bind, lifespan, **kw):
        host, port = bind
        return _Server(
            uvicorn.Config(
                asgi,
                host=host,
                port=port,
                lifespan=lifespan,
                log_config=None,
                access_log=False,
                **kw,
            )
        )

    proxy_srv = server(app, proxy, "on")
    # Backstop: an SSE client that stopped reading can't hold shutdown forever.
    admin_srv = server(app.state.admin, admin, "off", timeout_graceful_shutdown=10)
    events = app.state.runtime.events

    def on_signal() -> None:
        # SSE streams never end on their own: end them so the admin server's
        # graceful shutdown doesn't wait on them.
        events.close()
        for s in (admin_srv, proxy_srv):
            if s.should_exit:
                s.force_exit = True
            s.should_exit = True

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, on_signal)

    proxy_task = asyncio.create_task(proxy_srv.serve())
    while not proxy_srv.started and not proxy_task.done():
        await asyncio.sleep(0.05)
    if proxy_task.done():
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


if __name__ == "__main__":
    raise SystemExit(main())
