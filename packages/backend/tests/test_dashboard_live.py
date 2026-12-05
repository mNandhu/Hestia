"""P3.11 end to end, as the dashboard does it, through real uvicorn: log in
with the key, then only the session cookie. A config edit has to pass the
guard (JSON, same origin) and the revision check, and the event stream
(cookie-authenticated) reports it."""

import asyncio

import httpx
from config_app import file_client, services_yaml
from test_events_live import STEP, frames, nxt, serve_admin

from conftest import API_KEY

PLAIN = {"upstream": "http://plain.test", "health_path": None, "readiness": "tcp"}


async def test_dashboard_session_edits_config_and_sees_it_live(tmp_path):
    async with (
        file_client(tmp_path, services_yaml({"plain": PLAIN})) as (_, app),
        serve_admin(app) as base,
    ):
        origin = {"Origin": base}
        async with httpx.AsyncClient(base_url=base, timeout=STEP) as c:
            r = await c.post("/api/v1/session", json={"key": API_KEY}, headers=origin)
            assert r.status_code == 204
            assert "hestia_session" in c.cookies  # from here on: cookie only

            cfg = (await c.get("/api/v1/config")).json()
            stale = {"If-Match": '"0000"', **origin}
            fresh = {"If-Match": f'"{cfg["revision"]}"', **origin}
            url = "/api/v1/config/services/plain"
            edited = {**PLAIN, "upstream": "http://moved.test"}

            async with c.stream("GET", "/api/v1/events", timeout=None) as stream:
                it = frames(stream)
                assert (await nxt(it))["event"] == "snapshot"

                # A form post (what a cross-site page can send without CORS).
                r = await c.put(url, data={"upstream": "x"}, headers=fresh)
                assert r.status_code == 415
                # Cross-origin JSON: the proxy listener is another origin.
                cross = {**fresh, "Origin": "http://127.0.0.1:1"}
                r = await c.put(url, json=edited, headers=cross)
                assert r.status_code == 403 and r.json()["kind"] == "cross_origin"
                # No Origin and no bearer: refused too.
                r = await c.put(
                    url, json=edited, headers={"If-Match": fresh["If-Match"]}
                )
                assert r.status_code == 403
                r = await c.put(url, json=edited, headers=stale)
                assert r.status_code == 412
                r = await c.put(url, json=edited, headers=origin)  # no If-Match
                assert r.status_code == 428

                r = await c.put(url, json=edited, headers=fresh)
                assert r.status_code == 200, r.text
                revision = r.json()["revision"]

                async def config_changed():
                    while (f := await nxt(it)).get("event") != "config.changed":
                        pass
                    return f

                f = await asyncio.wait_for(config_changed(), STEP)
                assert f["data"]["change"]["revision_after"] == revision
                assert f["data"]["change"]["changed"] == {"plain": ["upstream"]}

            # Logging out ends the session for every later request.
            r = await c.request("DELETE", "/api/v1/session", headers=origin)
            assert r.status_code == 204
            assert (await c.get("/api/v1/config")).status_code == 401
