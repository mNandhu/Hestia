"""Phase 3 seams: two listeners, auth on every management route, edit tiers,
rebind, the event bus and service change events."""

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.routing import iter_route_contexts

from hestia.core.config import Settings
from hestia.main import create_app
from hestia.services import lifecycle_service
from hestia.services.events import EventBus
from hestia.services.registry import (
    FIELD_TIERS,
    Registry,
    Service,
    tier_allowed,
)

from command_service import Marker
from conftest import SERVICES, admin_client, subscribers
from fake_upstream import FakeUpstream

# --- listeners and auth ------------------------------------------------------


def _api_routes(app):
    """Every management API route, including those of included routers."""
    return [
        r
        for r in iter_route_contexts(app.state.admin.routes)
        if r.path.startswith("/api/")
    ]


async def test_proxy_app_has_no_management_routes(make_client):
    async with make_client(FakeUpstream()) as (_, app):
        proxy = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=proxy, base_url="http://h") as c:
            assert (await c.get("/api/v1/services")).status_code == 404
            assert (await c.get("/openapi.json")).status_code == 404
            assert (await c.get("/health")).status_code == 200


async def test_every_management_route_requires_auth(make_client):
    async with make_client(FakeUpstream()) as (_, app):
        routes = _api_routes(app)
        assert routes
        async with admin_client(app) as c:
            for route in routes:
                if route.path.startswith("/api/v1/session"):
                    continue
                path = route.path.replace("{service_id}", "ollama")
                for method in route.methods:
                    r = await c.request(method, path, json={})
                    assert r.status_code in (401, 403), (method, path, r.status_code)
                    assert r.json()["kind"] in ("unauthorized", "cross_origin")


async def test_bearer_key(make_client):
    async with make_client(FakeUpstream()) as (_, app):
        async with admin_client(app) as c:
            r = await c.get("/api/v1/services")
            assert r.status_code == 401
            assert r.json() == {
                "kind": "unauthorized",
                "detail": "authentication required",
            }
            bad = {"Authorization": "Bearer nope"}
            assert (await c.get("/api/v1/services", headers=bad)).status_code == 401
            ok = {"Authorization": "Bearer test-key"}
            r = await c.get("/api/v1/services", headers=ok)
            assert r.status_code == 200 and len(r.json()) == 2


async def test_no_api_key_fails_closed(make_client):
    async with make_client(FakeUpstream(), api_key=None) as (c, _):
        r = await c.get("/api/v1/services")
        assert r.status_code == 503 and r.json()["kind"] == "auth_not_configured"


async def test_errors_use_the_envelope(make_client):
    async with make_client(FakeUpstream()) as (c, _):
        r = await c.get("/api/v1/services/nope")
        assert r.status_code == 404
        assert r.json() == {
            "kind": "unknown_service",
            "detail": "unknown service 'nope'",
        }
        r = await c.get("/api/v1/nothing-here")
        assert r.status_code == 404 and r.json()["kind"] == "not_found"


async def test_operation_ids_are_function_names(make_client):
    async with make_client(FakeUpstream()) as (_, app):
        ids = {r.name for r in _api_routes(app)}
        spec = app.state.admin.openapi()
    found = {
        op["operationId"] for path in spec["paths"].values() for op in path.values()
    }
    assert {"list_services", "get_service", "service_health"} <= found
    assert found <= ids


# --- edit tiers (D27) ----------------------------------------------------------


def test_every_service_field_has_a_tier():
    assert set(FIELD_TIERS) == set(Service.model_fields) - {"id"}


def test_lifecycle_key_fields_are_never_tuning():
    base = Service(
        id="x",
        upstream="http://a:1",
        driver="command",
        nodes=["n"],
        start=["a", "{node}"],
        stop=["b", "{node}"],
        status=["s", "{node}"],
        idle_command=["c"],
        idle_command_after_s=60,
        health_path="/health",
    )
    for field, tier in FIELD_TIERS.items():
        if tier != "tuning":
            continue
        # Changing a tuning field must never require a new instance.
        value = {
            "timeouts": {"connect_s": 1, "read_s": None},
            "health_ok_status": [200],
            "stopped_exit_codes": [3, 4],
            "command_timeout_s": 5,
            "idle_timeout_s": None,
            "idle_command_after_s": 30,
            "start_timeout_s": 5,
            "stop_confirm_s": 5,
            "max_waiting": 3,
            "health_path": "/ready",
            "wake_page": False,
            "ask_node": True,
        }[field]
        edited = Service.model_validate({**base.model_dump(), field: value})
        assert edited.changed_fields(base) == [field]
        assert edited.lifecycle_key() == base.lifecycle_key(), field


@pytest.mark.parametrize(
    ("tier", "level", "allowed"),
    [
        ("tuning", "off", False),
        ("tuning", "tuning", True),
        ("routing", "tuning", False),
        ("routing", "routing", True),
        ("exec", "routing", False),
        ("exec", "exec", True),
        ("tuning", "exec", True),
    ],
)
def test_tier_allowed(tier, level, allowed):
    assert tier_allowed(tier, level) is allowed


def test_registry_load_records_revision(tmp_path):
    p = tmp_path / "hestia.yml"
    p.write_text("services:\n  a:\n    upstream: http://a:1\n")
    r1 = Registry.load(p)
    p.write_text("services:\n  a:\n    upstream: http://a:2\n")
    r2 = Registry.load(p)
    assert r1.revision and r2.revision and r1.revision != r2.revision


# --- rebind and change events ----------------------------------------------------


async def test_rebind_applies_tuning_to_the_live_instance(make_client, tmp_path):
    m = Marker(tmp_path)
    async with make_client(FakeUpstream(), {"services": {"cmd": m.service()}}) as (
        c,
        app,
    ):
        inst = app.state.runtime.instance("cmd")
        lc = inst.lifecycle
        edited = inst.service.model_copy(
            update={"max_waiting": 7, "command_timeout_s": 3, "start_timeout_s": 8.5}
        )
        inst.rebind(edited)
        assert inst.service is edited and lc.service is edited
        assert inst.lifecycle is lc
        view = (await c.get("/api/v1/services/cmd")).json()
        assert view["start_timeout_s"] == 8.5 and view["max_waiting"] == 7
        moved = edited.model_copy(update={"start": ["other"]})
        with pytest.raises(ValueError):
            inst.rebind(moved)


async def test_service_view_state_age_resets_only_on_transition(
    make_client, tmp_path, monkeypatch
):
    now = time.monotonic()
    monkeypatch.setattr(
        lifecycle_service, "time", SimpleNamespace(monotonic=lambda: now)
    )
    m = Marker(tmp_path)
    async with make_client(FakeUpstream(), {"services": {"cmd": m.service()}}) as (
        c,
        app,
    ):
        lc = app.state.runtime.instance("cmd").lifecycle
        await lc.reconcile()
        view = (await c.get("/api/v1/services/cmd")).json()
        assert view["state"] == "cold" and view["state_age_s"] == 0.0

        now += 22.34
        await lc.reconcile()  # Still cold.
        view = (await c.get("/api/v1/services/cmd")).json()
        assert view["state"] == "cold" and view["state_age_s"] == 22.3

        m.path.touch()
        await lc.reconcile()
        view = (await c.get("/api/v1/services/cmd")).json()
        assert view["state"] == "ready" and view["state_age_s"] == 0.0


async def test_lifecycle_changes_publish_service_updated(make_client, tmp_path):
    m = Marker(tmp_path)
    async with make_client(FakeUpstream(), {"services": {"cmd": m.service()}}) as (
        c,
        app,
    ):
        rt = app.state.runtime
        with rt.events.subscribe() as sub:
            assert (await c.get("/services/cmd/x")).status_code == 200
            await asyncio.sleep(0)  # deferred notifications
            ev = await asyncio.wait_for(anext(sub), 1)
        assert ev.type == "service.updated" and ev.service_id == "cmd"
        assert ev.seq > sub.after_seq
        # A relinquished instance stays silent: see
        # test_removed_service_in_flight_request_finishes.


# --- event bus ---------------------------------------------------------------------


async def test_bus_delivers_in_order_after_subscribe():
    bus = EventBus()
    bus.publish("service.updated", "a")
    with bus.subscribe() as sub:
        assert sub.after_seq == 1
        bus.publish("service.updated", "b")
        bus.publish("service.removed", "c")
        got = [await anext(sub), await anext(sub)]
    assert [(e.seq, e.type, e.service_id) for e in got] == [
        (2, "service.updated", "b"),
        (3, "service.removed", "c"),
    ]
    assert subscribers(bus) == 0


async def test_bus_closes_a_slow_subscriber_without_a_gap():
    bus = EventBus()
    slow = bus.subscribe(max_queue=2)
    fast = bus.subscribe(max_queue=10)
    for i in range(3):
        bus.publish("service.updated", str(i))
    assert slow.close_reason == "overflow"
    assert [e async for e in slow] == []  # ends at once, delivers nothing more
    assert fast.close_reason is None and subscribers(bus) == 1
    bus.close()
    assert [e.service_id async for e in fast] == ["0", "1", "2"]
    assert fast.close_reason == "closed"


def test_settings_admin_defaults(tmp_path):
    s = Settings(home=tmp_path)
    assert s.port == 8080 and s.admin_port == 8081
    assert s.admin_bind_host == s.host
    assert s.config_edits == "exec" and s.api_key is None


def test_create_app_uses_one_runtime(tmp_path):
    app = create_app(Settings(home=tmp_path), Registry.from_dict(SERVICES))
    assert app.state.admin.state.runtime is app.state.runtime


@pytest.mark.parametrize("ttl", [float("inf"), float("nan"), 0])
def test_session_ttl_must_be_finite_and_positive(tmp_path, ttl):
    with pytest.raises(ValueError):
        Settings(home=tmp_path, session_ttl_s=ttl)


@pytest.mark.parametrize(
    ("key", "error", "warns"),
    [
        (None, True, None),
        ("", True, None),
        ("   ", True, None),
        (" " + "k" * 32, True, None),
        ("k" * 32 + "\n", True, None),
        ("short", False, "shorter than 32"),
        ("k" * 32, False, None),
    ],
)
def test_api_key_error_and_warning(tmp_path, key, error, warns):
    settings = Settings(home=tmp_path, api_key=key)
    assert (settings.api_key_error() is not None) == error
    w = settings.api_key_warning()
    assert (w is None) if warns is None else (warns in w)


def test_serve_refuses_to_start_without_an_api_key(tmp_path, monkeypatch, capsys):
    import os

    import hestia.main
    from hestia import cli

    (tmp_path / "hestia.yml").write_text("services: {}\n")
    monkeypatch.chdir(tmp_path)  # no stray .env
    for name in os.environ:  # settings match env names case-insensitively
        if name.upper().startswith("HESTIA_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HESTIA_HOME", str(tmp_path))

    def boom(*a, **k):
        raise AssertionError("the app was built")

    monkeypatch.setattr(hestia.main, "create_app", boom)
    assert cli.main(["serve"]) == 2
    assert "HESTIA_API_KEY is not set" in capsys.readouterr().err
