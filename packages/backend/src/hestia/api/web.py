"""Serve the built dashboard after the management routes (SPA fallback to index.html)."""

from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.routing import Match, Mount
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

_ASSET_CACHE = "public, max-age=31536000, immutable"
_CSP = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


# Paths the management app answers itself (including their 405s and slash redirects).
_RESERVED = ("/api", "/health")


def _route_path(scope: Scope) -> str:
    path, root = scope["path"], scope.get("root_path", "")
    return path[len(root) :] if root and path.startswith(root) else path


class DashboardMount(Mount):
    def __init__(self, directory: Path):
        super().__init__("/", app=DashboardFiles(directory=directory, check_dir=False))

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] != "http":
            return Match.NONE, {}
        # Leave API misses, method errors, and slash redirects to FastAPI.
        path = _route_path(scope)
        if any(path == p or path.startswith(p + "/") for p in _RESERVED):
            return Match.NONE, {}
        return super().matches(scope)


class DashboardFiles(StaticFiles):
    async def check_config(self) -> None:
        # A checkout can start before the dashboard has been built.
        pass

    async def get_response(self, path: str, scope: Scope) -> Response:
        # `..` never falls back to index.html (StaticFiles refuses to leave the root either way).
        if ".." in _route_path(scope).replace("\\", "/").split("/"):
            raise HTTPException(404)

        asset = Path(path).parts[:1] == ("assets",)
        try:
            response = await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404 or asset:
                raise
            path = "index.html"
            try:
                response = await super().get_response(path, scope)
            except HTTPException as index_error:
                if index_error.status_code != 404:
                    raise
                raise HTTPException(
                    404,
                    "Dashboard build missing. Run `just web-build` or use `just web`.",
                ) from index_error

        if Path(path).suffix.lower() in {".html", ".htm"}:
            response.headers.update(
                {
                    "Cache-Control": "no-cache",
                    "Content-Security-Policy": _CSP,
                    "X-Frame-Options": "DENY",
                    "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "same-origin",
                }
            )
        elif asset:
            response.headers["Cache-Control"] = _ASSET_CACHE
        return response
