"""The "starting up" page (P5.5, D31)."""

import asyncio
from pathlib import Path

import httpx
import pytest

from hestia.services.history import OperationRecord
from hestia.services.lifecycle_service import LifecycleState

from command_service import Marker
from fake_upstream import FakeUpstream

NAV = {
    "Accept": "text/html,application/xhtml+xml",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Dest": "document",
}
PAGE = (
    '<html><head><meta name="hestia-service" content="" />'
    '<script src="/_hestia/assets/wake-x.js"></script></head></html>'
)


@pytest.fixture
def web(tmp_path):
    d = tmp_path / "web"
    (d / "_hestia" / "assets").mkdir(parents=True)
    (d / "_hestia" / "wake.html").write_text(PAGE)
    (d / "_hestia" / "assets" / "wake-x.js").write_text("// page")
    return d


def ok_upstream():
    return FakeUpstream(lambda r: httpx.Response(200, text="the app"))


async def until(check, timeout_s=10.0):
    async with asyncio.timeout(timeout_s):
        while not check():
            await asyncio.sleep(0.02)


async def test_a_page_load_of_a_sleeping_service_gets_the_page_and_wakes_it(
    make_client, tmp_path, web
):
    m = Marker(tmp_path)
    services = {"services": {"cmd": m.service(start_delay_s=0.3)}}
    async with make_client(ok_upstream(), services, web_dir=web) as (c, _app):
        r = await c.get("/services/cmd/", headers=NAV)
        assert r.status_code == 503
        assert r.headers["retry-after"] == "2"
        assert r.headers["cache-control"] == "no-store"
        assert '<meta name="hestia-service" content="cmd" />' in r.text

        s = (await c.get("/_hestia/status/cmd")).json()
        assert s["id"] == "cmd" and s["state"] in ("cold", "starting", "unknown")
        assert s["waking"] is True
        await until(lambda: m.up)
        await until(lambda: app_state(_app) == "ready")
        s = (await c.get("/_hestia/status/cmd")).json()
        assert s["state"] == "ready" and s["expected_s"] is not None
        # Awake: the same load goes through.
        r = await c.get("/services/cmd/", headers=NAV)
        assert (r.status_code, r.text) == (200, "the app")
        assert m.starts == 1
        # Nothing holds it awake: the page's wake let go of its lease.
        assert _app.state.runtime.instance("cmd").lifecycle.in_flight == 0


def app_state(app) -> str:
    return app.state.runtime.instance("cmd").lifecycle.state


@pytest.mark.parametrize(
    "headers",
    [
        {},  # an API client
        {"Accept": "application/json"},
        {"Accept": "text/html", "X-Requested-With": "XMLHttpRequest"},
        {"Accept": "text/html", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty"},
        {
            "Accept": "text/html",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "iframe",
        },
    ],
)
async def test_anything_but_a_page_load_waits_for_the_start(
    make_client, tmp_path, web, headers
):
    m = Marker(tmp_path)
    async with make_client(
        ok_upstream(), {"services": {"cmd": m.service()}}, web_dir=web
    ) as (c, _):
        r = await c.get("/services/cmd/", headers=headers)
        assert (r.status_code, r.text) == (200, "the app")


async def test_a_post_or_a_page_load_without_fetch_metadata(make_client, tmp_path, web):
    m = Marker(tmp_path)
    async with make_client(
        ok_upstream(), {"services": {"cmd": m.service()}}, web_dir=web
    ) as (c, _):
        assert (await c.post("/services/cmd/", headers=NAV)).status_code == 200
    m2 = Marker(tmp_path, "b")
    async with make_client(
        ok_upstream(), {"services": {"b": m2.service()}}, web_dir=web
    ) as (c, _):
        # Plain HTTP: browsers send no Sec-Fetch-* there. A navigation still
        # says Upgrade-Insecure-Requests; a fetch() asking for HTML doesn't.
        assert (
            await c.get("/services/b/", headers={"Accept": "text/html"})
        ).status_code == 200
        await c.post("/api/v1/services/b/stop", params={"force": "true"})
        r = await c.get(
            "/services/b/",
            headers={"Accept": "text/html", "Upgrade-Insecure-Requests": "1"},
        )
        assert r.status_code == 503


async def test_off_per_service_and_never_for_unmanaged(make_client, tmp_path, web):
    m = Marker(tmp_path)
    services = {
        "services": {
            "cmd": m.service(wake_page=False),
            "plain": {"upstream": "http://plain.test"},
        }
    }
    async with make_client(ok_upstream(), services, web_dir=web) as (c, _):
        assert (await c.get("/services/cmd/", headers=NAV)).status_code == 200
        assert (await c.get("/services/plain/", headers=NAV)).status_code == 200
        s = (await c.get("/_hestia/status/plain")).json()
        assert s["state"] is None


async def test_a_failed_start_shows_kind_and_exit_code_only(make_client, tmp_path, web):
    m = Marker(tmp_path)
    async with make_client(
        ok_upstream(), {"services": {"cmd": m.service(start_exit=7)}}, web_dir=web
    ) as (c, app):
        assert (await c.get("/services/cmd/", headers=NAV)).status_code == 503
        await until(lambda: app_state(app) == "failed")
        r = await c.get("/_hestia/status/cmd")
        body = r.json()
        assert body["error"] == {"kind": "command_failed", "exit_code": 7}
        assert body["retry_in_s"] > 0
        assert "secret-output" not in r.text
        # Still the page while it backs off (not the 503 JSON a script gets).
        assert (await c.get("/services/cmd/", headers=NAV)).status_code == 503


async def test_one_background_wake_for_many_page_loads(make_client, tmp_path, web):
    m = Marker(tmp_path)
    async with make_client(
        ok_upstream(), {"services": {"cmd": m.service(start_delay_s=0.3)}}, web_dir=web
    ) as (c, app):
        for _ in range(5):
            assert (await c.get("/services/cmd/", headers=NAV)).status_code == 503
        await until(lambda: app_state(app) == "ready")
        assert m.starts == 1


async def test_unknown_service_and_assets(make_client, tmp_path, web):
    async with make_client(ok_upstream(), web_dir=web) as (c, _):
        assert (await c.get("/_hestia/status/nope")).status_code == 404
        r = await c.get("/_hestia/assets/wake-x.js")
        assert r.status_code == 200 and "immutable" in r.headers["cache-control"]


async def test_a_plain_page_when_the_dashboard_isnt_built(make_client, tmp_path):
    m = Marker(tmp_path)
    async with make_client(
        ok_upstream(),
        {"services": {"cmd": m.service()}},
        web_dir=tmp_path / "missing",
    ) as (c, app):
        r = await c.get("/services/cmd/", headers=NAV)
        assert r.status_code == 503 and 'http-equiv="refresh"' in r.text
        await until(lambda: app_state(app) == "ready")


def test_the_built_page_has_the_tag_the_proxy_fills_in():
    # The proxy puts the service id into this exact tag: a drift would leave
    # the page without an id.
    from hestia.api.wake import _META

    page = Path(__file__).parents[2] / "frontend" / "wake.html"
    assert page.read_text().count(_META) == 1


async def test_the_usual_start_is_the_median_of_recent_good_ones(
    make_client, tmp_path, web
):
    m = Marker(tmp_path)
    async with make_client(
        ok_upstream(), {"services": {"cmd": m.service()}}, web_dir=web
    ) as (c, app):
        history = app.state.runtime.history

        def add(duration_s, kind="start", outcome="ok"):
            history.add_operation(
                OperationRecord(
                    service_id="cmd",
                    kind=kind,
                    trigger="request",
                    started_at=0.0,
                    duration_s=duration_s,
                    outcome=outcome,
                    final_state=LifecycleState.COLD,
                )
            )

        async def usual():
            return (await c.get("/_hestia/status/cmd")).json()["expected_s"]

        add(1.0, kind="stop")
        add(1.0, outcome="error")
        assert await usual() is None
        for d in (100.0, 100.0, 5.0, 6.0, 90.0, 4.0, 5.5):  # the last five count
            add(d)
        assert await usual() == 5.5


async def test_nothing_waking_a_sleeping_service_says_so(make_client, tmp_path, web):
    m = Marker(tmp_path)
    async with make_client(
        ok_upstream(), {"services": {"cmd": m.service()}}, web_dir=web
    ) as (c, app):
        await until(lambda: app_state(app) == "cold")
        s = (await c.get("/_hestia/status/cmd")).json()
        assert s["waking"] is False  # the page loads itself again, which wakes it


async def test_the_page_of_a_held_service_does_not_wake_it(make_client, tmp_path, web):
    m = Marker(tmp_path)
    services = {"services": {"cmd": m.service()}}
    async with make_client(ok_upstream(), services, web_dir=web) as (c, app):
        await app.state.runtime.instance("cmd").lifecycle.reconcile()
        app.state.runtime.instance("cmd").lifecycle.hold()
        assert (await c.get("/services/cmd/", headers=NAV)).status_code == 503
        s = (await c.get("/_hestia/status/cmd")).json()
        assert s["held"] is True and s["waking"] is False and s["state"] == "cold"
        assert m.starts == 0


@pytest.mark.parametrize(
    "icon", ["favicon.ico", "apple-touch-icon.png", "apple-touch-icon-120x120.png"]
)
async def test_an_icon_request_does_not_wake_it(make_client, tmp_path, web, icon):
    # The browser sends it by itself as soon as it shows the page.
    m = Marker(tmp_path)
    services = {"services": {"cmd": m.service()}}
    async with make_client(ok_upstream(), services, web_dir=web) as (c, app):
        await app.state.runtime.instance("cmd").lifecycle.reconcile()
        r = await c.get(f"/services/cmd/{icon}")
        assert (r.status_code, r.json()["kind"]) == (503, "asleep")
        assert r.headers["cache-control"] == "no-store"
        assert m.starts == 0 and app_state(app) == "cold"
        assert (await c.get(f"/services/cmd/img/{icon}")).text == "the app"
        assert (await c.get(f"/services/cmd/{icon}")).text == "the app"
