import contextlib

import httpx
import pytest

from hestia.core.config import Settings
from hestia.main import create_app
from hestia.services.registry import Registry

from fake_upstream import FakeUpstream

API_KEY = "test-key"
SERVICES = {
    "services": {
        "ollama": {"upstream": "http://ollama.test:11434", "health_path": "/api/tags"},
        "sub": {"upstream": "http://sub.test/base/"},
    }
}


@pytest.fixture
def upstream() -> FakeUpstream:
    return FakeUpstream()


class SplitTransport(httpx.AsyncBaseTransport):
    """One test client for both listeners: `/api/...` goes to the management
    app (with the test API key unless the request has its own Authorization),
    everything else to the proxy app. Tests of auth itself should use
    `admin_client(app)` instead, which adds nothing."""

    def __init__(self, app):
        self.proxy = httpx.ASGITransport(app=app, client=("10.0.0.7", 5555))
        self.admin = httpx.ASGITransport(app=app.state.admin, client=("10.0.0.7", 5555))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/api/"):
            if "authorization" not in request.headers:
                request.headers["Authorization"] = f"Bearer {API_KEY}"
            return await self.admin.handle_async_request(request)
        return await self.proxy.handle_async_request(request)


def subscribers(bus) -> int:
    """Open subscriptions on an `EventBus` (private: nothing but tests needs
    the count)."""
    return len(bus._subs)


def admin_client(app, **kwargs) -> httpx.AsyncClient:
    """A plain client for the management app: no credentials added."""
    transport = httpx.ASGITransport(app=app.state.admin, client=("10.0.0.7", 5555))
    return httpx.AsyncClient(
        transport=transport, base_url="http://hestia.test:8081", **kwargs
    )


@pytest.fixture
def make_client(tmp_path):
    """make_client(upstream, services?, **settings) -> async context yielding
    (client, app). `app` is the proxy app (`app.state.admin` the management
    app); the client reaches both (see SplitTransport). The API key defaults
    to API_KEY."""

    @contextlib.asynccontextmanager
    async def _make(up: FakeUpstream, services: dict = SERVICES, **settings):
        settings.setdefault("api_key", API_KEY)
        app = create_app(
            Settings(home=tmp_path, **settings), Registry.from_dict(services), up
        )
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=SplitTransport(app), base_url="http://hestia.test"
            ) as c:
                yield c, app

    return _make
