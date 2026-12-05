import pytest

from conftest import API_KEY, admin_client

INDEX = "<!doctype html><title>Hestia test dashboard</title>"
ASSET = "console.log('Hestia test dashboard');"
ASSET_PATH = "/assets/app-abc123.js"
HTML_HEADERS = {
    "cache-control": "no-cache",
    "content-security-policy": (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
}


@pytest.fixture
def web_dir(tmp_path):
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text(INDEX)
    (web / ASSET_PATH.lstrip("/")).write_text(ASSET)
    (web / "robots.txt").write_text("User-agent: *\nDisallow: /\n")
    return web


@pytest.fixture
async def dashboard(make_client, upstream, web_dir, monkeypatch):
    monkeypatch.setenv("HESTIA_WEB_DIR", web_dir.name)
    async with make_client(upstream) as (_, app), admin_client(app) as admin:
        yield admin


@pytest.mark.parametrize(
    "path", ["/", "/index.html", "/services/ollama", "/config", "/login"]
)
async def test_dashboard_html_is_public_and_protected_by_headers(dashboard, path):
    response = await dashboard.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.text == INDEX
    for name, value in HTML_HEADERS.items():
        assert response.headers[name] == value


@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_dashboard_serves_immutable_assets(dashboard, method):
    response = await dashboard.request(method, ASSET_PATH)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert response.headers["content-length"] == str(len(ASSET))
    assert response.text == (ASSET if method == "GET" else "")


async def test_dashboard_serves_other_files_directly(dashboard):
    response = await dashboard.get("/robots.txt")
    assert response.status_code == 200
    assert response.text == "User-agent: *\nDisallow: /\n"


async def test_dashboard_head_fallback_and_revalidation(dashboard):
    response = await dashboard.head("/services/ollama")
    assert response.status_code == 200
    assert response.content == b""
    assert response.headers["content-length"] == str(len(INDEX))
    assert response.headers["cache-control"] == "no-cache"

    revalidated = await dashboard.get(
        "/services/ollama", headers={"If-None-Match": response.headers["etag"]}
    )
    assert revalidated.status_code == 304
    assert revalidated.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize(
    "path", ["/api", "/api/", "/api/v1/unknown", "/api/v2/whatever"]
)
async def test_dashboard_leaves_api_misses_to_the_api(dashboard, path):
    response = await dashboard.get(path)
    assert response.status_code == 404
    assert response.json()["kind"] == "not_found"


@pytest.mark.parametrize(
    "path", ["/apix", "/apiary", "/healthz", "/services/my.service"]
)
async def test_dashboard_serves_lookalike_paths(dashboard, path):
    # Only `/api`, `/health` and what's under them are reserved; prefixes alone are not.
    response = await dashboard.get(path)
    assert response.status_code == 200
    assert response.text == INDEX


async def test_dashboard_leaves_health_method_and_slash_handling_to_the_app(dashboard):
    head = await dashboard.head("/health")
    assert head.status_code == 405
    assert "content-security-policy" not in head.headers
    slash = await dashboard.get("/health/")
    assert slash.status_code in (307, 404)
    assert "content-security-policy" not in slash.headers


async def test_html_headers_stay_off_api_responses(dashboard):
    response = await dashboard.get(
        "/api/v1/services", headers={"Authorization": f"Bearer {API_KEY}"}
    )
    assert not {"content-security-policy", "x-frame-options"} & set(response.headers)


async def test_empty_web_dir_setting_is_rejected(monkeypatch):
    from pydantic import ValidationError

    from hestia.core.config import Settings

    monkeypatch.setenv("HESTIA_WEB_DIR", "")
    with pytest.raises(ValidationError):
        Settings()


async def test_dashboard_leaves_health_and_authenticated_api_routes_available(
    dashboard,
):
    assert (await dashboard.get("/health")).json() == {"status": "ok"}
    assert (await dashboard.get("/api/v1/services")).status_code == 401
    response = await dashboard.get(
        "/api/v1/services", headers={"Authorization": f"Bearer {API_KEY}"}
    )
    assert response.status_code == 200


async def test_dashboard_missing_asset_is_a_404(dashboard):
    response = await dashboard.get("/assets/stale.js")
    assert response.status_code == 404
    assert response.json()["kind"] == "not_found"


async def test_dashboard_does_not_serve_files_outside_web_dir(dashboard, web_dir):
    (web_dir.parent / "outside.txt").write_text("outside the web directory")
    (web_dir / "assets" / "outside.txt").symlink_to(web_dir.parent / "outside.txt")

    for path in ("/..%2foutside.txt", "/assets/outside.txt"):
        response = await dashboard.get(path)
        assert response.status_code == 404
        assert response.json()["kind"] == "not_found"


async def test_dashboard_post_passes_through_management_guard(dashboard):
    rejected = await dashboard.post("/login", json={})
    assert rejected.status_code == 403
    assert rejected.json()["kind"] == "cross_origin"

    same_origin = await dashboard.post(
        "/login", json={}, headers={"Origin": "http://hestia.test:8081"}
    )
    assert same_origin.status_code == 405
    assert same_origin.headers["allow"] == "GET, HEAD"


async def test_proxy_does_not_serve_dashboard(make_client, upstream, web_dir):
    async with make_client(upstream, web_dir=web_dir) as (proxy, _):
        for path in ("/", ASSET_PATH, "/login"):
            assert (await proxy.get(path)).status_code == 404


async def test_admin_starts_without_dashboard_build(make_client, upstream, tmp_path):
    async with make_client(upstream, web_dir=tmp_path / "missing") as (client, app):
        async with admin_client(app) as admin:
            response = await admin.get("/")
        assert response.status_code == 404
        detail = response.json()["detail"]
        assert "`just web-build`" in detail
        assert "`just web`" in detail
        assert (await client.get("/api/v1/services")).status_code == 200
