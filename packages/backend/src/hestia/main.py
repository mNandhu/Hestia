"""App factory: two ASGI apps over one Runtime (D3, D16).

- The **proxy app** (`/services/...`, `/health`) is open to the tailnet. It owns
  the lifespan: the shared upstream HTTP client and `Runtime.open`/`aclose`.
- The **management app** (`/api/v1/...`, `/health`, the public dashboard) runs
  on its own port and protects the API. It has no lifespan of its own: it reads
  the same Runtime, so serve it only while the proxy app's lifespan is open
  (`hestia serve` starts it after the proxy and stops it first).

`create_app` returns the proxy app; the management app is `app.state.admin`.
"""

from contextlib import asynccontextmanager
from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx
from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute

from hestia import __version__
from hestia.api import config, docs, events, metrics, proxy, services, session
from hestia.api import errors as api_errors
from hestia.api.auth import require_auth
from hestia.api.csrf import ManagementGuard
from hestia.api.web import DashboardMount
from hestia.core.access_log import AccessLog
from hestia.core.config import API_PREFIX, Settings
from hestia.core.logging_setup import setup_logging
from hestia.services.auth import AuthRateLimiter
from hestia.services.config_io import ConfigWorkers
from hestia.services.config_store import sweep_temp_files
from hestia.services.registry import Registry
from hestia.services.runtime import Runtime


def _operation_id(route: APIRoute) -> str:
    """Stable `operationId` = the endpoint function's name (D15). Renaming a
    route function renames the generated client method: treat it as API."""
    return route.name


def create_admin_app(runtime: Runtime) -> FastAPI:
    from time import time

    app = FastAPI(
        title="Hestia management API",
        version=__version__,
        description=docs.API_DESCRIPTION,
        openapi_tags=docs.API_TAGS,
        docs_url=None,
        redoc_url=None,
        generate_unique_id_function=_operation_id,
    )
    app.state.runtime = runtime
    app.state.session_clock = time
    app.state.auth_rate_limiter = AuthRateLimiter()
    # The bounded worker threads config writes do their file I/O in.
    app.state.config_io = ConfigWorkers()
    api_errors.install(app)

    app.include_router(docs.router)
    app.mount(docs.ASSETS_URL, docs.DocsAssets(directory=docs.ASSETS_DIR))

    @app.get("/health", include_in_schema=False)
    async def health():
        return {"status": "ok"}

    # The session router protects its status endpoint directly, leaving login
    # and logout accessible without credentials.
    app.include_router(session.router, prefix=API_PREFIX)
    protected = [Depends(require_auth)]
    for module in (services, config, events, metrics):
        app.include_router(
            module.router,
            prefix=API_PREFIX,
            dependencies=protected,
            responses=api_errors.errors(401, 429, 503),
        )
    app.router.routes.append(DashboardMount(runtime.settings.web_path))
    app.add_middleware(ManagementGuard)
    app.add_middleware(AccessLog, listener="admin")
    return app


def create_app(
    settings: Settings | None = None,
    registry: Registry | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    """The proxy app (owns the lifespan); the management app is
    `app.state.admin`. `registry` and `transport` are injection points for tests."""
    settings = settings or Settings()
    setup_logging(settings.log_level)
    runtime = Runtime(
        settings=settings, registry=registry or Registry.load(settings.config_path)
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # trust_env=False: a gateway must not route through HTTP(S)_PROXY from its env.
        # timeout=None here; each proxied request sets its Service's own timeouts.
        # cookies: the client is shared by all callers, so it must never store
        # upstream Set-Cookie (it would replay one caller's session for another).
        # Cookies still pass through as plain headers both ways.
        async with httpx.AsyncClient(
            transport=transport,
            trust_env=False,
            timeout=None,
            cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
        ) as client:
            # Temp files a config write left behind (a crash, a stuck fsync at
            # exit). No write of this process can be using one yet.
            sweep_temp_files(settings.config_path)
            try:
                # Builds service instances and starts the idle monitor and
                # boot reconciliation in the background; serving doesn't wait
                # for them. Inside the `try`: if building fails, what `open`
                # set up is still closed.
                await runtime.open(client)
                yield
            finally:
                await runtime.aclose()

    app = FastAPI(
        title="Hestia", version=__version__, lifespan=lifespan, openapi_url=None
    )
    app.state.runtime = runtime
    app.state.admin = create_admin_app(runtime)

    @app.get("/health", include_in_schema=False)
    async def health():
        return {"status": "ok"}

    app.include_router(proxy.router)
    app.router.routes.extend(proxy.socket_routes)
    app.add_middleware(AccessLog, listener="proxy")
    return app
