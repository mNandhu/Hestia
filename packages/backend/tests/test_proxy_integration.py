import asyncio

import httpx
import pytest
from pydantic import HttpUrl

from fake_upstream import FakeUpstream, Stream, read_timeout, refuse


def activity(app, sid):
    return app.state.runtime.instance(sid).lifecycle


async def test_forwards_path_query_method_and_body(make_client):
    up = FakeUpstream(lambda r: httpx.Response(201, json={"ok": True}))
    async with make_client(up) as (c, app):
        r = await c.post("/services/ollama/api/chat?stream=true", content=b'{"m":1}')
    assert r.status_code == 201 and r.json() == {"ok": True}
    req = up.requests[0]
    assert req.method == "POST"
    assert str(req.url) == "http://ollama.test:11434/api/chat?stream=true"
    assert up.bodies[0] == b'{"m":1}'


async def test_upstream_base_path_is_kept(make_client):
    up = FakeUpstream()
    async with make_client(up) as (c, _):
        await c.get("/services/sub/x/y")
        await c.get("/services/sub")
        await c.get("/services/sub/")
    assert [str(r.url) for r in up.requests] == [
        "http://sub.test/base/x/y",
        "http://sub.test/base/",
        "http://sub.test/base/",
    ]


@pytest.mark.parametrize("prefix", ["/services/sub/", "/services/%73ub%2F"])
async def test_forwards_raw_path_suffix_under_upstream_base(make_client, prefix):
    up = FakeUpstream()
    async with make_client(up) as (c, _):
        r = await c.get(prefix + "%2Ffirst//a%2fb%3Fc%23d?key=a%2Fb")
        assert r.status_code == 200
    assert up.requests[0].url.raw_path == b"/base/%2Ffirst//a%2fb%3Fc%23d?key=a%2Fb"


async def test_double_slash_under_an_upstream_without_base_path(make_client):
    up = FakeUpstream()
    async with make_client(up) as (c, _):
        await c.get("/services/ollama//x?q=1")
        await c.get("/services/ollama//")
    assert [r.url.raw_path for r in up.requests] == [b"//x?q=1", b"//"]


async def test_bodyless_get_sends_no_body_headers(make_client):
    up = FakeUpstream()
    async with make_client(up) as (c, _):
        await c.get("/services/ollama/api/tags")
    h = up.requests[0].headers
    assert "transfer-encoding" not in h and "content-length" not in h


async def test_request_headers(make_client):
    up = FakeUpstream()
    async with make_client(up) as (c, _):
        await c.get(
            "/services/ollama/x",
            headers={
                "authorization": "Bearer t",
                "connection": "keep-alive, x-secret-hop",
                "x-secret-hop": "drop me",
                "x-forwarded-for": "1.2.3.4",
                "x-forwarded-proto": "https",
                "x-forwarded-host": "spoof.test",
                "x-forwarded-prefix": "/spoof",
                "x-forwarded-port": "443",
                "forwarded": "host=evil.test;proto=https",
            },
        )
    h = up.requests[0].headers
    assert h["authorization"] == "Bearer t"
    assert h["host"] == "ollama.test:11434"
    assert "x-secret-hop" not in h
    # httpx sets its own `connection: keep-alive` for the upstream hop; the client's
    # Connection value (naming x-secret-hop) must not be forwarded.
    assert "x-secret-hop" not in h.get("connection", "")
    assert h["x-forwarded-for"] == "1.2.3.4, 10.0.0.7"
    assert h.get_list("x-forwarded-proto") == ["http"]
    assert h.get_list("x-forwarded-host") == ["hestia.test"]
    assert h.get_list("x-forwarded-prefix") == ["/services/ollama"]
    assert "x-forwarded-port" not in h and "forwarded" not in h


async def test_response_keeps_repeated_headers_and_drops_hop_by_hop(make_client):
    headers = [
        ("set-cookie", "a=1"),
        ("set-cookie", "b=2"),
        ("x-up", "1"),
        ("keep-alive", "timeout=5"),
    ]
    up = FakeUpstream(lambda r: httpx.Response(200, headers=headers, text="hi"))
    async with make_client(up) as (c, _):
        r = await c.get("/services/ollama/")
    assert r.headers.get_list("set-cookie") == ["a=1", "b=2"]
    assert r.headers["x-up"] == "1" and "keep-alive" not in r.headers
    assert r.text == "hi"


async def test_unknown_service_404(make_client):
    async with make_client(FakeUpstream()) as (c, _):
        r = await c.get("/services/nope/x")
    assert r.status_code == 404 and r.json()["kind"] == "unknown_service"


async def test_unreachable_502_and_not_left_in_flight(make_client):
    async with make_client(FakeUpstream(refuse)) as (c, app):
        r = await c.get("/services/ollama/x")
        assert r.status_code == 502 and r.json()["kind"] == "upstream_unreachable"
        assert activity(app, "ollama").in_flight == 0


async def test_legacy_upstream_credentials_do_not_appear_in_view_or_error(make_client):
    up = FakeUpstream(refuse)
    async with make_client(up) as (c, app):
        service = app.state.runtime.instance("ollama").service
        service.upstream = HttpUrl(
            "http://private-user:private-password@legacy.test/base"
        )
        view = await c.get("/api/v1/services/ollama")
        assert view.status_code == 200
        assert view.json()["upstream"] == "http://legacy.test/base"
        r = await c.get("/services/ollama/x")
        assert r.status_code == 502
        assert "http://legacy.test/base" in r.json()["detail"]
        assert "private-user" not in r.text
        assert "private-password" not in r.text
        assert "authorization" not in up.requests[0].headers


async def test_timeout_504(make_client):
    async with make_client(FakeUpstream(read_timeout)) as (c, app):
        r = await c.get("/services/ollama/x")
        assert r.status_code == 504 and r.json()["kind"] == "upstream_timeout"
        assert activity(app, "ollama").in_flight == 0


async def test_in_flight_released_and_upstream_closed_after_stream(make_client):
    async def body():
        yield b"a"
        yield b"b"

    stream = Stream(body())
    async with make_client(
        FakeUpstream(lambda r: httpx.Response(200, stream=stream))
    ) as (c, app):
        r = await c.get("/services/ollama/x")
        assert r.content == b"ab"
        assert activity(app, "ollama").in_flight == 0
        assert stream.closed


async def test_upstream_error_mid_stream_does_not_look_complete(make_client):
    async def body():
        yield b"partial"
        raise httpx.RemoteProtocolError("peer closed")

    stream = Stream(body())
    async with make_client(
        FakeUpstream(lambda r: httpx.Response(200, stream=stream))
    ) as (c, app):
        try:
            r = await c.get("/services/ollama/x")
            completed = r.content == b"partial"
        except Exception:
            completed = False
        assert not completed, (
            "truncated upstream body must not be delivered as a complete response"
        )
        await asyncio.sleep(0)
        assert activity(app, "ollama").in_flight == 0
        assert stream.closed


async def test_upstream_cookies_are_not_shared_between_clients(make_client):
    # The upstream client is shared by every proxied request; a cookie jar on it
    # would replay one client's session cookie on another client's request.
    def handler(r):
        if r.url.path == "/login":
            return httpx.Response(200, headers={"set-cookie": "session=alice; Path=/"})
        return httpx.Response(200)

    up = FakeUpstream(handler)
    async with make_client(up) as (c, _):
        r = await c.get("/services/ollama/login")
        c.cookies.clear()  # the second request comes from a different client
        await c.get("/services/ollama/me")
        await c.get("/services/ollama/me", headers={"cookie": "session=bob"})
    assert r.headers["set-cookie"] == "session=alice; Path=/"
    assert "cookie" not in up.requests[1].headers
    assert up.requests[2].headers["cookie"] == "session=bob"


async def test_dashboard_session_never_reaches_or_leaves_upstreams(make_client):
    # Cookies ignore ports: a browser logged into the management listener also
    # sends its session cookie to the proxy listener (D26).
    up = FakeUpstream(
        lambda r: httpx.Response(
            200,
            headers=[
                ("set-cookie", "hestia_session=evil; Path=/"),
                ("set-cookie", "__Host-hestia_session=evil; Path=/; Secure"),
                ("set-cookie", "app=1; Path=/"),
            ],
        )
    )
    async with make_client(up) as (c, _):
        r = await c.get(
            "/services/ollama/x",
            headers={
                "cookie": "a=1; hestia_session=tok; b=2; __Host-hestia_session=tok"
            },
        )
        c.cookies.clear()
        await c.get("/services/ollama/x", headers={"cookie": "hestia_session=tok"})
    assert up.requests[0].headers["cookie"] == "a=1; b=2"
    assert "cookie" not in up.requests[1].headers
    assert r.headers.get_list("set-cookie") == ["app=1; Path=/"]
