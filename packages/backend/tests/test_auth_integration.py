from http.cookies import SimpleCookie

import pytest
from fastapi import Depends, Response

from hestia.api.auth import require_auth
from hestia.api.csrf import ManagementGuard
from hestia.services.auth import AuthRateLimiter

from conftest import API_KEY, admin_client

SESSION = "/api/v1/session"
HTTP_ORIGIN = "http://hestia.test:8081"
HTTPS_ORIGIN = "https://hestia.test:8081"
PROXY_ORIGIN = "http://hestia.test:8080"
BEARER = {"Authorization": f"Bearer {API_KEY}"}


@pytest.mark.parametrize(
    ("origin", "cookie_name", "other_name", "secure"),
    [
        (HTTP_ORIGIN, "hestia_session", "__Host-hestia_session", False),
        (HTTPS_ORIGIN, "__Host-hestia_session", "hestia_session", True),
    ],
)
async def test_session_login_and_logout(
    make_client, upstream, origin, cookie_name, other_name, secure
):
    async with (
        make_client(upstream, session_ttl_s=60.5) as (_, app),
        admin_client(app) as client,
    ):
        app.state.admin.state.session_clock = lambda: 1000
        url = origin + SESSION
        headers = {"Origin": origin}

        response = await client.post(url, json={"key": API_KEY}, headers=headers)
        assert response.status_code == 204 and response.content == b""
        cookies = SimpleCookie(response.headers["set-cookie"])
        assert list(cookies) == [cookie_name]
        cookie = cookies[cookie_name]
        assert cookie["path"] == "/" and not cookie["domain"]
        assert cookie["httponly"] and cookie["samesite"].lower() == "strict"
        assert bool(cookie["secure"]) is secure
        assert cookie["max-age"] == "61"

        response = await client.get(url)
        assert response.status_code == 200
        assert response.json() == {
            "authenticated": True,
            "via": "cookie",
            "expires_at": 1060.5,
        }
        response = await client.get(
            url, headers={"Cookie": f"{other_name}={cookie.value}"}
        )
        assert response.status_code == 401

        response = await client.delete(url, headers=headers)
        assert response.status_code == 204 and response.content == b""
        cleared = SimpleCookie()
        for value in response.headers.get_list("set-cookie"):
            cleared.load(value)
        assert set(cleared) == {cookie_name, other_name}
        assert all(cookie["max-age"] == "0" for cookie in cleared.values())
        assert cleared["__Host-hestia_session"]["secure"]
        assert (await client.get(url)).status_code == 401

        # Logout only clears the client jar. An issued token is stateless.
        response = await client.get(
            url, headers={"Cookie": f"{cookie_name}={cookie.value}"}
        )
        assert response.status_code == 200


async def test_session_requires_auth_and_reports_bearer(make_client, upstream):
    async with make_client(upstream) as (_, app), admin_client(app) as client:
        response = await client.get(SESSION)
        assert response.status_code == 401
        assert response.json()["kind"] == "unauthorized"

        response = await client.get(SESSION, headers=BEARER)
        assert response.status_code == 200
        assert response.json() == {
            "authenticated": True,
            "via": "bearer",
            "expires_at": None,
        }

        response = await client.delete(SESSION, headers={"Origin": HTTP_ORIGIN})
        assert response.status_code == 204


@pytest.mark.parametrize("key", [None, "", "   "])
async def test_login_fails_closed_without_a_key(make_client, upstream, key):
    async with (
        make_client(upstream, api_key=key) as (_, app),
        admin_client(app) as client,
    ):
        response = await client.post(
            SESSION, json={"key": ""}, headers={"Origin": HTTP_ORIGIN}
        )
        assert response.status_code == 503
        assert response.json()["kind"] == "auth_not_configured"


async def test_login_rate_limit_and_retry(make_client, upstream):
    now = 1000
    async with make_client(upstream) as (_, app), admin_client(app) as client:
        app.state.admin.state.auth_rate_limiter.clock = lambda: now
        headers = {"Sec-Fetch-Site": "same-origin"}
        for _ in range(5):
            response = await client.post(
                SESSION, json={"key": "wrong"}, headers=headers
            )
            assert response.status_code == 401
            assert response.json() == {
                "kind": "unauthorized",
                "detail": "invalid API key",
            }
            assert "WWW-Authenticate" not in response.headers

        response = await client.post(SESSION, json={"key": API_KEY}, headers=headers)
        assert response.status_code == 429
        assert response.json() == {
            "kind": "rate_limited",
            "detail": "too many login attempts",
        }
        assert response.headers["Retry-After"] == "12"

        now += 12
        response = await client.post(SESSION, json={"key": API_KEY}, headers=headers)
        assert response.status_code == 204


def test_login_rate_limit_tracks_ips_and_evicts_oldest():
    limiter = AuthRateLimiter(clock=lambda: 1000, max_ips=2)
    for _ in range(5):
        assert limiter.consume("10.0.0.1") is None
    assert limiter.consume("10.0.0.1") == 12
    assert limiter.consume("10.0.0.2") is None
    assert limiter.consume("10.0.0.3") is None
    assert limiter.consume("10.0.0.1") is None


async def test_session_expires(make_client, upstream):
    now = 1000
    async with (
        make_client(upstream, session_ttl_s=60) as (_, app),
        admin_client(app) as client,
    ):
        app.state.admin.state.session_clock = lambda: now
        response = await client.post(
            SESSION, json={"key": API_KEY}, headers={"Origin": HTTP_ORIGIN}
        )
        assert response.status_code == 204
        assert (await client.get(SESSION)).status_code == 200
        now += 60
        assert (await client.get(SESSION)).status_code == 401


async def test_key_rotation_invalidates_existing_session(make_client, upstream):
    async with make_client(upstream) as (_, app), admin_client(app) as client:
        response = await client.post(
            SESSION, json={"key": API_KEY}, headers={"Origin": HTTP_ORIGIN}
        )
        assert response.status_code == 204
        assert (await client.get(SESSION)).status_code == 200
        cookie = client.cookies["hestia_session"]

    async with (
        make_client(upstream, api_key="rotated-key") as (_, app),
        admin_client(app) as client,
    ):
        response = await client.get(
            SESSION, headers={"Cookie": f"hestia_session={cookie}"}
        )
        assert response.status_code == 401
        assert response.json()["kind"] == "unauthorized"


@pytest.mark.parametrize("authorization", ["", "Basic nope", "Bearer nope"])
async def test_authorization_header_prevents_cookie_fallback(
    make_client, upstream, authorization
):
    async with make_client(upstream) as (_, app), admin_client(app) as client:
        response = await client.post(
            SESSION, json={"key": API_KEY}, headers={"Origin": HTTP_ORIGIN}
        )
        assert response.status_code == 204
        response = await client.get(SESSION, headers={"Authorization": authorization})
        assert response.status_code == 401
        assert response.json()["kind"] == "unauthorized"


@pytest.mark.parametrize(
    ("headers", "content_type", "status", "kind"),
    [
        ({"Origin": PROXY_ORIGIN}, "application/json", 403, "cross_origin"),
        (
            {"Origin": "null", "Sec-Fetch-Site": "same-origin"},
            "application/json",
            403,
            "cross_origin",
        ),
        ({}, "application/json", 403, "cross_origin"),
        (
            {"Origin": HTTP_ORIGIN},
            "application/x-www-form-urlencoded",
            415,
            "unsupported_media_type",
        ),
        ({"Origin": HTTP_ORIGIN}, "application/json; charset=utf-8", 204, None),
        ({"Sec-Fetch-Site": "same-origin"}, "application/json", 204, None),
        (BEARER, "application/json", 204, None),
        ({**BEARER, "Origin": PROXY_ORIGIN}, "application/json", 403, "cross_origin"),
    ],
)
async def test_guard_on_protected_mutation(
    make_client, upstream, headers, content_type, status, kind
):
    async with make_client(upstream) as (_, app), admin_client(app) as client:

        @app.state.admin.post("/api/v1/mutation", dependencies=[Depends(require_auth)])
        async def mutation():
            return Response(status_code=204)

        response = await client.post(
            SESSION, json={"key": API_KEY}, headers={"Origin": HTTP_ORIGIN}
        )
        assert response.status_code == 204
        response = await client.post(
            "/api/v1/mutation",
            content="{}"
            if content_type.startswith("application/json")
            else "field=value",
            headers={**headers, "Content-Type": content_type},
        )
        assert response.status_code == status
        if kind:
            assert response.json()["kind"] == kind


async def test_guard_does_not_apply_to_get(make_client, upstream):
    async with make_client(upstream) as (_, app), admin_client(app) as client:
        response = await client.request(
            "GET",
            SESSION,
            content="field=value",
            headers={
                **BEARER,
                "Origin": "null",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        assert response.status_code == 200


async def test_guard_rejects_transfer_encoded_body_without_reading_it():
    async def downstream(scope, receive, send):
        pytest.fail("the guard passed a non-JSON body through")

    async def receive():
        pytest.fail("the guard tried to read the request body")

    messages = []

    async def send(message):
        messages.append(message)

    await ManagementGuard(downstream)(
        {
            "type": "http",
            "method": "POST",
            "scheme": "http",
            "headers": [(b"transfer-encoding", b"chunked")],
        },
        receive,
        send,
    )
    assert messages[0]["status"] == 415


@pytest.mark.parametrize("scope_type", ["lifespan"])
async def test_guard_passes_lifespan_through(scope_type):
    scope = {"type": scope_type}
    seen = []

    async def downstream(scope, receive, send):
        seen.append(scope)

    async def receive():
        pytest.fail("the guard tried to receive")

    async def send(message):
        pytest.fail("the guard tried to send")

    await ManagementGuard(downstream)(scope, receive, send)
    assert seen == [scope]


async def test_wrong_bearer_keys_share_the_login_rate_limit(make_client, upstream):
    now = 1000
    async with make_client(upstream) as (_, app), admin_client(app) as client:
        app.state.admin.state.auth_rate_limiter.clock = lambda: now
        wrong = {"Authorization": "Bearer wrong"}
        for _ in range(4):
            r = await client.get("/api/v1/services", headers=wrong)
            assert r.status_code == 401
        # Missing credentials and bad cookies are not guesses: never charged.
        for _ in range(10):
            assert (await client.get("/api/v1/services")).status_code == 401
            r = await client.get(
                "/api/v1/services", headers={"Cookie": "hestia_session=" + "x" * 76}
            )
            assert r.status_code == 401
        r = await client.post(
            SESSION, json={"key": "wrong"}, headers={"Sec-Fetch-Site": "same-origin"}
        )
        assert r.status_code == 401  # the fifth guess
        # Limited: even the right key is refused before it is checked.
        r = await client.get("/api/v1/services", headers=BEARER)
        assert r.status_code == 429 and r.json()["kind"] == "rate_limited"
        assert r.headers["Retry-After"] == "12"
        now += 12
        assert (await client.get("/api/v1/services", headers=BEARER)).status_code == 200
        # A right key spends nothing.
        for _ in range(10):
            r = await client.get("/api/v1/services", headers=BEARER)
            assert r.status_code == 200


@pytest.mark.parametrize(
    ("headers", "accepted"),
    [
        ({"Origin": HTTP_ORIGIN}, True),
        ({"Origin": PROXY_ORIGIN}, False),
        ({}, False),
        ({"Authorization": "Bearer x"}, True),  # not a browser; auth decides
    ],
)
async def test_guard_checks_the_origin_of_websocket_handshakes(headers, accepted):
    async def app(scope, receive, send):
        await receive()
        await send({"type": "websocket.accept"})

    sent = []

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        sent.append(message["type"])

    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    scope = {
        "type": "websocket",
        "scheme": "ws",
        "path": "/api/v1/x",
        "headers": [(b"host", b"hestia.test:8081"), *raw],
    }
    await ManagementGuard(app)(scope, receive, send)
    assert sent == (["websocket.accept"] if accepted else ["websocket.close"])
