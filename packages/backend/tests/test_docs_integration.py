import re
from html.parser import HTMLParser

import httpx
import pytest


class DocsPage(HTMLParser):
    def __init__(self, html: str):
        super().__init__()
        self.assets: dict[str, str] = {}
        self.nonces: list[str | None] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag in {"script", "style"}:
            self.nonces.append(attributes.get("nonce"))
        if tag == "script" and (src := attributes.get("src")):
            self.assets[src] = "javascript"
        if tag == "link" and (href := attributes.get("href")):
            self.assets[href] = (
                "text/css" if attributes.get("rel") == "stylesheet" else "image/png"
            )


@pytest.mark.parametrize("root_path", ["", "/hestia"])
@pytest.mark.parametrize(
    ("route", "expected_assets"),
    [
        ("/docs", {"swagger-ui-bundle.js", "swagger-ui.css", "favicon-32x32.png"}),
        ("/redoc", {"redoc.standalone.js", "favicon-32x32.png"}),
    ],
)
async def test_docs_serve_local_assets_under_csp(
    make_client, upstream, root_path, route, expected_assets
):
    async with make_client(upstream) as (_, app):
        transport = httpx.ASGITransport(app=app.state.admin, root_path=root_path)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://hestia.test:8081"
        ) as client:
            response = await client.get(root_path + route)
            assert response.status_code == 200
            assert "./openapi.json" in response.text

            page = DocsPage(response.text)
            policy = dict(
                directive.strip().split(" ", 1)
                for directive in response.headers["Content-Security-Policy"].split(";")
            )
            nonce = page.nonces[0]
            assert nonce and set(page.nonces) == {nonce}
            assert policy["script-src"] == f"'nonce-{nonce}'"
            assert policy["style-src"] == f"'self' 'nonce-{nonce}'"
            assert policy["default-src"] == "'none'"
            assert policy["connect-src"] == "'self'"
            assert policy["frame-ancestors"] == "'none'"
            assert policy["worker-src"] == ("blob:" if route == "/redoc" else "'none'")
            if route == "/docs":
                assert '"validatorUrl": null' in response.text

            again = await client.get(root_path + route)
            assert nonce not in DocsPage(again.text).nonces

            assert {path.rsplit("/", 1)[-1] for path in page.assets} == expected_assets
            for path, content_type in page.assets.items():
                asset_url = response.url.join(path)
                assert asset_url.netloc == response.url.netloc
                assert asset_url.scheme == response.url.scheme
                assert asset_url.path.startswith(f"{root_path}/_docs/")
                asset = await client.get(asset_url)
                assert asset.status_code == 200
                assert content_type in asset.headers["Content-Type"]
                assert asset.content

            schema = await client.get(response.url.join("./openapi.json"))
            assert schema.status_code == 200
            assert schema.json()["info"]["title"] == "Hestia management API"


def test_vendored_redoc_keeps_the_csp_patch():
    """The ReDoc bundle is patched (docs_assets/README.md): re-vendoring
    without re-applying the patch breaks /redoc under its CSP."""
    from hestia.api.docs import ASSETS_DIR

    bundle = (ASSETS_DIR / "redoc-2.5.4" / "redoc.standalone.js").read_text()
    assert "n.nc||globalThis.document?.currentScript?.nonce" in bundle
    assert "cdn.redoc.ly" not in bundle


def test_vendored_assets_do_not_point_at_source_maps():
    """No `.map` files are shipped, so the comments only cause 404s in devtools."""
    from hestia.api.docs import ASSETS_DIR

    for path in ASSETS_DIR.rglob("*"):
        if path.suffix in {".js", ".css"}:
            assert not re.search(
                r"^(//|/\*)# sourceMappingURL", path.read_text(), re.M
            ), path


@pytest.mark.parametrize(
    ("path", "content_type"),
    [
        ("swagger-ui-5.32.14/LICENSE", "text/plain"),
        ("swagger-ui-5.32.14/NOTICE", "text/plain"),
        ("redoc-2.5.4/LICENSE", "text/plain"),
        ("swagger-ui-5.32.14/swagger-ui.css", "text/css"),
        ("redoc-2.5.4/redoc.standalone.js", "javascript"),
    ],
)
async def test_docs_assets_have_a_content_type_and_nosniff(
    make_client, upstream, path, content_type
):
    async with make_client(upstream) as (_, app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app.state.admin),
            base_url="http://hestia.test:8081",
        ) as client:
            r = await client.get(f"/_docs/{path}")
    assert r.status_code == 200
    assert content_type in r.headers["Content-Type"]
    assert r.headers["X-Content-Type-Options"] == "nosniff"


async def test_csp_stays_on_the_docs_pages(make_client, upstream):
    async with make_client(upstream) as (c, _):
        r = await c.get("/api/v1/session")
        assert "content-security-policy" not in r.headers
        r = await c.get("/api/openapi.json")
        assert "content-security-policy" not in r.headers
