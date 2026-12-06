"""Management auth (D26): one principal, full access.

`require_auth` protects every management API route except login and logout
(see `main.create_admin_app`). Rules:

- `HESTIA_API_KEY` unset → 503 `auth_not_configured` (fail closed). `hestia serve`
  refuses to start without one; this covers apps built without it (tests, embedding).
- An `Authorization` header present → it alone decides: `Bearer <key>`,
  constant-time compare; anything else → 401. Never fall back to the cookie
  (the origin check exempts bearer requests, so a bogus header must not let a
  cookie request through it).
- Otherwise the session cookie for the request scheme, else 401 `unauthorized`.
- Wrong keys (login or bearer) count against the per-IP `AuthRateLimiter` (429).
"""

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from hestia.api.errors import ApiError
from hestia.services import auth
from hestia.services.runtime import get_runtime
from hestia.services.session_tokens import SECURE_SESSION_COOKIE, SESSION_COOKIE

_bearer = HTTPBearer(
    scheme_name="Hestia API key",
    description="Enter the value of `HESTIA_API_KEY`.",
    auto_error=False,
)


def session_cookie_name(request: Request) -> str:
    return SECURE_SESSION_COOKIE if request.url.scheme == "https" else SESSION_COOKIE


def configured_api_key(request: Request) -> bytes:
    try:
        return auth.configured_api_key(get_runtime(request).settings.api_key)
    except auth.AuthNotConfigured as exc:
        raise ApiError(
            503, "auth_not_configured", "set HESTIA_API_KEY to use the management API"
        ) from exc


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def rate_limited(
    retry_after: int, detail: str = "too many failed authentication attempts"
) -> ApiError:
    return ApiError(
        429, "rate_limited", detail, headers={"Retry-After": str(retry_after)}
    )


def unauthorized(detail: str, *, challenge: bool = True) -> ApiError:
    return ApiError(
        401,
        "unauthorized",
        detail,
        headers={"WWW-Authenticate": "Bearer"} if challenge else None,
    )


async def require_auth(
    request: Request,
    bearer: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> None:
    key = configured_api_key(request)
    headers = request.headers.getlist("authorization")
    if headers:
        credentials = bearer.credentials if len(headers) == 1 and bearer else None
        try:
            auth.authenticate_bearer(
                credentials,
                key,
                request.app.state.auth_rate_limiter,
                client_ip(request),
            )
        except auth.AuthRateLimited as exc:
            raise rate_limited(exc.retry_after) from exc
        except auth.InvalidKey as exc:
            raise unauthorized("invalid API key") from exc
        request.state.session_expires_at = None
        return

    cookie = request.cookies.get(session_cookie_name(request))
    try:
        request.state.session_expires_at = auth.authenticate_cookie(
            cookie, key, request.app.state.session_clock
        )
    except auth.AuthenticationRequired as exc:
        raise unauthorized("authentication required") from exc
