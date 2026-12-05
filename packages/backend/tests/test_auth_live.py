"""HTTPS behind `tailscale serve` (or any TLS proxy on the same host), through
real uvicorn: the proxy talks plain HTTP to the management port from loopback
and says the client used HTTPS in `X-Forwarded-Proto`. uvicorn trusts that
from `FORWARDED_ALLOW_IPS` (default 127.0.0.1), so the request's scheme is
`https`: the `__Host-` cookie is used and `Origin` must be `https://<host>`."""

import asyncio
import socket

import httpx
import pytest
import uvicorn

from hestia.core.config import Settings
from hestia.main import create_app
from hestia.services.registry import Registry

from conftest import API_KEY, SERVICES

HOST = "hestia.tail1234.ts.net"
TLS = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "100.64.0.7", "Host": HOST}


@pytest.fixture
async def admin_base(tmp_path, monkeypatch):
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    app = create_app(
        Settings(home=tmp_path, api_key=API_KEY), Registry.from_dict(SERVICES)
    )
    servers = []
    for asgi, lifespan in ((app, "on"), (app.state.admin, "off")):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(
            uvicorn.Config(asgi, log_config=None, lifespan=lifespan)
        )
        servers.append((server, asyncio.create_task(server.serve(sockets=[sock]))))
        while not server.started:
            await asyncio.sleep(0.01)
    yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    for server, task in reversed(servers):
        server.should_exit = True
        await task


async def test_login_behind_a_local_tls_proxy(admin_base):
    async with httpx.AsyncClient(base_url=admin_base) as c:
        login = await c.post(
            "/api/v1/session",
            json={"key": API_KEY},
            headers={**TLS, "Origin": f"https://{HOST}"},
        )
        assert login.status_code == 204, login.text
        cookie = login.headers["set-cookie"]
        assert cookie.startswith("__Host-hestia_session=")
        assert "Secure" in cookie and "Path=/" in cookie and "Domain" not in cookie
        token = cookie.split(";", 1)[0].split("=", 1)[1]

        session = {"Cookie": f"__Host-hestia_session={token}"}
        r = await c.get("/api/v1/session", headers={**TLS, **session})
        assert r.status_code == 200 and r.json()["via"] == "cookie"
        # Without the proxy's header the request is plain HTTP: wrong cookie name.
        r = await c.get("/api/v1/session", headers={"Host": HOST, **session})
        assert r.status_code == 401

        # The http:// origin is a different origin once the scheme is https.
        r = await c.post(
            "/api/v1/session",
            json={"key": API_KEY},
            headers={**TLS, "Origin": f"http://{HOST}"},
        )
        assert r.status_code == 403 and r.json()["kind"] == "cross_origin"
