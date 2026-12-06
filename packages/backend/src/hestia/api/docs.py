"""OpenAPI group descriptions and the management Swagger page."""

from pathlib import Path
from secrets import token_urlsafe

from fastapi import APIRouter
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

router = APIRouter(include_in_schema=False)

API_DESCRIPTION = """Select **Authorize** and enter your `HESTIA_API_KEY`, or send
`Authorization: Bearer <key>` from a script. The browser can also use a
same-origin dashboard session cookie.

**Authentication.** Operations marked with a lock require it; without valid
credentials they return **401**. Only these need none: `POST /api/v1/session`
(sign in), `DELETE /api/v1/session` (sign out), and `GET /health`.

Application traffic goes to `/services/{service_id}/{path}` on the proxy
listener. Both listeners expose `GET /health` for liveness.
"""

API_TAGS = [
    {
        "name": "session",
        "description": """Sign in and sign out need no credentials. **Check authentication**
requires them and never returns `authenticated: false`: a missing or invalid
credential is a **401**, so a 200 always means signed in.
""",
    },
    {
        "name": "services",
        "description": """Requires authentication.

For start, stop, and restart, **200** means the action finished.
Check `ok` and `error` for the outcome. With **202**, the action is still
running. Its end arrives on `GET /api/v1/events` as `action.finished` with
the response's `action_id` (subscribe before you send the action).
""",
    },
    {
        "name": "config",
        "description": """Requires authentication.

Writes update the file and reload the registry. Copy the latest
`ETag` into `If-Match`. A missing header returns **428** and a stale revision
returns **412**. Check `edit_level` and `tiers` for allowed changes.
""",
    },
    {"name": "events", "description": "Requires authentication."},
    {"name": "metrics", "description": "Requires authentication."},
]

# Pinned npm assets from swagger-ui-dist and redoc, shipped in the backend.
ASSETS_DIR = Path(__file__).with_name("docs_assets")
ASSETS_URL = "/_docs"


class DocsAssets(StaticFiles):
    """The vendored assets, never sniffed: the extensionless `LICENSE` and
    `NOTICE` files would otherwise go out as `application/octet-stream`."""

    def file_response(self, full_path, *args, **kwargs):
        response = super().file_response(full_path, *args, **kwargs)
        if not Path(full_path).suffix:
            response.headers["Content-Type"] = "text/plain; charset=utf-8"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response


_SWAGGER_ASSETS = f".{ASSETS_URL}/swagger-ui-5.32.14"
_REDOC_ASSETS = f".{ASSETS_URL}/redoc-2.5.4"
_FAVICON = f"{_SWAGGER_ASSETS}/favicon-32x32.png"
_SYSTEM_THEME = """
<script>
  const colorScheme = window.matchMedia("(prefers-color-scheme: dark)");
  const applyTheme = () => {
    document.documentElement.classList.toggle("dark-mode", colorScheme.matches);
  };
  applyTheme();
  colorScheme.addEventListener("change", applyTheme);
</script>
"""


def _docs_page(html: str, *, search_worker: bool = False) -> HTMLResponse:
    nonce = token_urlsafe()
    worker_src = "blob:" if search_worker else "'none'"
    return HTMLResponse(
        html.replace("<script", f'<script nonce="{nonce}"').replace(
            "<style>", f'<style nonce="{nonce}">'
        ),
        headers={
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'nonce-{nonce}'; "
                f"style-src 'self' 'nonce-{nonce}'; worker-src {worker_src}; "
                "img-src 'self' data:; connect-src 'self'; "
                "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
            ),
        },
    )


@router.get("/docs")
async def swagger() -> HTMLResponse:
    page = get_swagger_ui_html(
        openapi_url="./openapi.json",
        title="Hestia management API - Swagger UI",
        swagger_js_url=f"{_SWAGGER_ASSETS}/swagger-ui-bundle.js",
        swagger_css_url=f"{_SWAGGER_ASSETS}/swagger-ui.css",
        swagger_favicon_url=_FAVICON,
        swagger_ui_parameters={"validatorUrl": None},
    )
    return _docs_page(
        page.body.decode().replace("</head>", f"{_SYSTEM_THEME}</head>", 1)
    )


@router.get("/redoc")
async def redoc() -> HTMLResponse:
    # ReDoc uses the same nonce for the styles it generates, and runs its
    # bundled search indexer in a blob worker.
    return _docs_page(
        f"""<!doctype html>
<html lang="en">
  <head>
    <title>Hestia management API - ReDoc</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <link rel="icon" href="{_FAVICON}">
    <style>body {{ margin: 0; }}</style>
  </head>
  <body>
    <noscript>ReDoc requires JavaScript to render the API documentation.</noscript>
    <div id="redoc"></div>
    <script src="{_REDOC_ASSETS}/redoc.standalone.js"></script>
    <script>
      Redoc.init("./openapi.json", {{ nonce: document.currentScript.nonce }},
                 document.getElementById("redoc"));
    </script>
  </body>
</html>
""",
        search_worker=True,
    )
