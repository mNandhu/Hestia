"""A service's own listener port (P5.6, D32): the registry, config writes and
the request mapping. The listeners themselves (bound, moved by an edit,
closed) are in test_serve_live.py."""

import httpx
import pytest

from hestia.api.service_port import service_port_app
from hestia.services.registry import FIELD_TIERS, Registry, RegistryError

from command_service import Marker
from config_app import file_client, jput, services_yaml
from fake_upstream import FakeUpstream

PLAIN = {"upstream": "http://plain.test", "health_path": None, "readiness": "tcp"}
NAV = {
    "Accept": "text/html",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Dest": "document",
}


def echo() -> FakeUpstream:
    return FakeUpstream(
        lambda r: httpx.Response(
            200,
            text=f"{r.url.raw_path.decode()} {r.headers.get('x-forwarded-prefix', '-')}",
        )
    )


def on_port(app, port: int) -> httpx.AsyncClient:
    """A client for the service port `port` (the wrapper over the proxy app)."""
    asgi = service_port_app(app, app.state.runtime, port)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=asgi, client=("10.0.0.7", 5555)),
        base_url=f"http://hestia:{port}",
    )


# --- the registry ----------------------------------------------------------------


@pytest.mark.parametrize("port", [0, 65536, "x", "7670", True])
def test_a_port_is_a_tcp_port(port):
    with pytest.raises(RegistryError, match="port"):
        Registry.from_dict({"services": {"a": {**PLAIN, "port": port}}})


def test_two_services_cant_share_a_port():
    with pytest.raises(RegistryError, match="port: 7670 is also set on 'b'") as e:
        Registry.from_dict(
            {"services": {"a": {**PLAIN, "port": 7670}, "b": {**PLAIN, "port": 7670}}}
        )
    assert [i.loc for i in e.value.issues] == [("port",)]


def test_a_port_cant_be_a_loopback_upstreams_own():
    # A tunnel's local end: Hestia would bind it first and proxy to itself.
    tunnelled = {"upstream": "https://localhost:17670", "tunnel": ["ssh"]}
    with pytest.raises(RegistryError, match="17670 is the local port of 'c'"):
        Registry.from_dict(
            {"services": {"c": tunnelled, "a": {**PLAIN, "port": 17670}}}
        )


def test_a_port_is_routing_and_applies_to_the_live_instance():
    assert FIELD_TIERS["port"] == "routing"
    (a,) = Registry.from_dict({"services": {"a": PLAIN}}).all()
    (b,) = Registry.from_dict({"services": {"a": {**PLAIN, "port": 7670}}}).all()
    assert a.lifecycle_key() == b.lifecycle_key()  # no restart for it


# --- config writes ------------------------------------------------------------------


async def test_a_write_cant_take_hestias_own_ports_or_anothers(tmp_path):
    text = services_yaml({"plain": PLAIN, "other": {**PLAIN, "port": 7000}})
    async with file_client(tmp_path, text, port=8080, admin_port=8081) as (c, _):
        rev = (await c.get("/api/v1/config")).json()["revision"]
        url = "/api/v1/config/services/plain"
        for port, says in [
            (8080, "8080 is the proxy's"),
            (8081, "8081 is the dashboard's"),
            (7000, "7000 is also set on 'other'"),
        ]:
            r = await jput(c, url, {**PLAIN, "port": port}, rev)
            assert r.status_code == 422, r.text
            issues = r.json()["issues"]
            assert {"loc": ["port"], "msg": says} in issues["plain"], issues
        r = await jput(c, url, {**PLAIN, "port": 7001}, rev)
        assert r.status_code == 200, r.text


# --- requests on the port ------------------------------------------------------------


async def test_served_at_the_root_without_a_prefix(make_client):
    services = {"services": {"a": {**PLAIN, "port": 7670}}}
    async with make_client(echo(), services) as (c, app):
        async with on_port(app, 7670) as p:
            assert (await p.get("/")).text == "/ -"
            assert (await p.get("/login?next=%2Fx")).text == "/login?next=%2Fx -"
            assert (await p.get("/a%2Fb/c")).text == "/a%2Fb/c -"
        # The shared path is unchanged.
        r = await c.get("/services/a/login")
        assert r.text == "/login /services/a"


async def test_a_port_no_service_has_says_so(make_client):
    services = {"services": {"a": {**PLAIN, "port": 7670}}}
    async with make_client(echo(), services) as (_c, app):
        async with on_port(app, 7671) as p:
            r = await p.get("/")
        assert r.status_code == 404
        assert r.json()["detail"] == "no service on port 7671"


async def test_the_wake_page_and_its_status_on_the_port(make_client, tmp_path):
    m = Marker(tmp_path)
    services = {
        "services": {"cmd": m.service(port=7670), "other": {**PLAIN, "port": 7671}}
    }
    async with make_client(echo(), services) as (_c, app):
        async with on_port(app, 7670) as p:
            r = await p.get("/", headers=NAV)
            assert r.status_code == 503  # the starting-up page (or its fallback)
            assert (await p.get("/_hestia/status/cmd")).json()["id"] == "cmd"
            # Only this port's service.
            r = await p.get("/_hestia/status/other")
            assert (r.status_code, r.json()["detail"]) == (404, "unknown service")


# --- hestia serve / check ------------------------------------------------------------


@pytest.mark.parametrize("cmd", ["serve", "check"])
def test_serve_and_check_refuse_hestias_own_ports(tmp_path, monkeypatch, capsys, cmd):
    # Serving would let the service port take the dashboard's first.
    from hestia import cli

    config = tmp_path / "hestia.yml"
    config.write_text(services_yaml({"a": {**PLAIN, "port": 8081}}))
    monkeypatch.setenv("HESTIA_CONFIG_FILE", str(config))
    monkeypatch.setenv("HESTIA_ADMIN_PORT", "8081")
    monkeypatch.setenv("HESTIA_API_KEY", "test-key")

    async def serve(*args, **kwargs):
        raise AssertionError("served")

    monkeypatch.setattr(cli, "serve_listeners", serve)
    assert cli.main([cmd]) in (1, 2)
    assert "service 'a': port: 8081 is the dashboard's" in capsys.readouterr().err
