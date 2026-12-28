"""Hestia's host names (D35): the allowlist and `<id>.<domain>`."""

import httpx
import pytest
from pydantic import ValidationError

from hestia.api.hosts import host_name
from hestia.api.service_port import service_port_app
from hestia.core.config import Settings

from command_service import Marker
from fake_upstream import FakeUpstream

SERVICES = {
    "services": {
        "a": {"upstream": "http://a.test", "rewrite_origin": True, "port": 7670},
        "b": {"upstream": "http://b.test"},
    }
}
HOSTS = "hestia, Hestia.tail.example."


def echo() -> FakeUpstream:
    return FakeUpstream(
        lambda r: httpx.Response(
            200,
            json={
                "url": str(r.url),
                "prefix": r.headers.get("x-forwarded-prefix"),
                "host": r.headers.get("x-forwarded-host"),
                "origin": r.headers.get("origin"),
            },
        )
    )


@pytest.mark.parametrize(
    "value, name",
    [
        ("Hestia:8080", "hestia"),
        ("hestia.example.:80", "hestia.example"),
        ("[::1]:8080", "::1"),
        ("127.0.0.1", "127.0.0.1"),
        ("", ""),
    ],
)
def test_host_name(value, name):
    assert host_name(value) == name


@pytest.mark.parametrize("value", ["http://hestia", "hestia:8080", "*.example", "a b"])
def test_settings_take_bare_host_names(value):
    for field in ("public_hosts", "service_domain"):
        with pytest.raises(ValidationError, match="is not a host name"):
            Settings(**{field: value})


async def test_without_an_allowlist_any_host_is_served(make_client):
    async with make_client(echo(), SERVICES) as (c, _):
        r = await c.get("/services/a/", headers={"Host": "evil.example"})
        assert r.status_code == 200


@pytest.mark.parametrize(
    "host, status",
    [
        ("hestia:8080", 200),
        ("HESTIA.tail.example", 200),
        ("100.64.0.7:8080", 200),
        ("[fd7a::1]:8080", 200),
        ("localhost:8080", 200),
        ("evil.example", 421),
        ("hestia.evil.example", 421),
        ("a.hestia", 421),
    ],
)
async def test_the_allowlist(make_client, host, status):
    up = echo()
    async with make_client(up, SERVICES, public_hosts=HOSTS) as (c, app):
        for path in ("/services/a/", "/health", "/_hestia/status/a"):
            r = await c.get(path, headers={"Host": host})
            assert r.status_code == status, path
        if status == 421:
            assert r.json()["kind"] == "unknown_host"
        # A service's own port is a proxy listener too.
        asgi = service_port_app(app, app.state.runtime, 7670)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=asgi), base_url="http://x"
        ) as port:
            r = await port.get("/", headers={"Host": host})
            assert r.status_code == status


async def test_a_trusted_proxys_client_is_checked_too(make_client):
    async with make_client(
        echo(), SERVICES, public_hosts=HOSTS, trusted_proxies="10.0.0.0/8"
    ) as (c, _):
        for host, forwarded, status in [
            ("127.0.0.1:8080", "hestia", 200),
            ("127.0.0.1:8080", "evil.example", 421),
            # A page can send this header itself if the front passes it on.
            ("evil.example", "hestia", 421),
        ]:
            r = await c.get(
                "/services/a/", headers={"Host": host, "X-Forwarded-Host": forwarded}
            )
            assert r.status_code == status, (host, forwarded)


async def test_a_name_per_service(make_client):
    async with make_client(echo(), SERVICES, service_domain="Hestia.example") as (c, _):
        r = await c.get(
            "/login%2Fx?q=1",
            headers={
                "Host": "A.hestia.example:8080",
                "Origin": "http://a.hestia.example:8080",
            },
        )
        assert r.json() == {
            "url": "http://a.test/login%2Fx?q=1",
            "prefix": None,
            "host": "A.hestia.example:8080",
            "origin": "http://a.test",
        }
        # Not a service's name: as usual.
        for host in ("nope.hestia.example", "x.a.hestia.example", "hestia.example"):
            r = await c.get("/services/b/", headers={"Host": host})
            assert r.json()["url"] == "http://b.test/", host
        # The shared path stays the service's own under its name.
        r = await c.get("/services/b/", headers={"Host": "a.hestia.example"})
        assert r.json()["url"] == "http://a.test/services/b/"


async def test_service_names_pass_the_allowlist_and_hestias_own_name_wins(make_client):
    services = {
        "services": {**SERVICES["services"], "hestia": {"upstream": "http://h"}}
    }
    async with make_client(
        echo(), services, service_domain="example", public_hosts="hestia.example"
    ) as (c, _):
        r = await c.get("/", headers={"Host": "a.example"})
        assert r.json()["url"] == "http://a.test/"
        assert (await c.get("/", headers={"Host": "z.example"})).status_code == 421
        r = await c.get("/services/b/", headers={"Host": "hestia.example"})
        assert r.json()["url"] == "http://b.test/"


async def test_the_wake_page_works_under_a_service_name(make_client, tmp_path):
    m = Marker(tmp_path)
    async with make_client(
        echo(),
        {"services": {"cmd": m.service(), "b": {"upstream": "http://b"}}},
        service_domain="hestia.example",
    ) as (c, _):
        c.headers["Host"] = "cmd.hestia.example"
        nav = {
            "Accept": "text/html",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "document",
        }
        assert (await c.get("/", headers=nav)).status_code == 503
        assert (await c.get("/_hestia/status/cmd")).json()["id"] == "cmd"
        assert (await c.get("/_hestia/status/b")).status_code == 404
