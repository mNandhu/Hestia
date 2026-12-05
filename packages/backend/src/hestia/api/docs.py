"""OpenAPI group descriptions and the management Swagger page."""

from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse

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
running. Follow `operation.finished` or check operation history.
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

# This release includes Swagger UI's native dark-mode styles.
_SWAGGER_ASSETS = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.32.14"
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


def swagger_page(openapi_url: str) -> HTMLResponse:
    page = get_swagger_ui_html(
        openapi_url=openapi_url,
        title="Hestia management API - Swagger UI",
        swagger_js_url=f"{_SWAGGER_ASSETS}/swagger-ui-bundle.js",
        swagger_css_url=f"{_SWAGGER_ASSETS}/swagger-ui.css",
    )
    return HTMLResponse(
        page.body.decode().replace("</head>", f"{_SYSTEM_THEME}</head>", 1)
    )
