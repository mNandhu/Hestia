"""Exchange the API key for a dashboard session, inspect it, and log out (D26)."""

import math
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, SecretStr

from hestia.api.auth import (
    client_ip,
    configured_api_key,
    rate_limited,
    require_auth,
    session_cookie_name,
    unauthorized,
)
from hestia.api.errors import errors
from hestia.services import auth
from hestia.services.runtime import get_runtime
from hestia.services.session_tokens import SECURE_SESSION_COOKIE, SESSION_COOKIE

router = APIRouter(prefix="/session", tags=["session"])


class SessionLogin(BaseModel):
    key: SecretStr = Field(description="The configured Hestia API key.")


class SessionStatus(BaseModel):
    authenticated: Literal[True]
    via: Literal["bearer", "cookie"]
    expires_at: float | None = Field(
        description="Session expiry as a Unix timestamp in seconds, or null for bearer authentication."
    )


@router.post(
    "",
    summary="Sign in",
    status_code=204,
    response_description="Session cookie set. The response body is empty.",
    response_class=Response,
    responses=errors(401, 403, 415, 422, 429, 503),
)
async def create_session(login: SessionLogin, request: Request) -> Response:
    """Returns an HttpOnly session cookie. For direct sign-in, set `Origin` to the
    management origin. On 429, wait the number of seconds in `Retry-After`."""
    key = configured_api_key(request)
    ttl_s = get_runtime(request).settings.session_ttl_s
    try:
        token = auth.sign_in(
            login.key,
            key,
            request.app.state.auth_rate_limiter,
            client_ip(request),
            ttl_s=ttl_s,
            clock=request.app.state.session_clock,
        )
    except auth.AuthRateLimited as exc:
        raise rate_limited(exc.retry_after, "too many login attempts") from exc
    except auth.InvalidKey as exc:
        raise unauthorized("invalid API key", challenge=False) from exc
    name = session_cookie_name(request)
    response = Response(status_code=204)
    response.set_cookie(
        name,
        token,
        max_age=math.ceil(ttl_s),  # Max-Age only accepts whole seconds.
        path="/",
        secure=name == SECURE_SESSION_COOKIE,
        httponly=True,
        samesite="strict",
    )
    return response


@router.delete(
    "",
    summary="Sign out",
    status_code=204,
    response_description="Session cookies cleared. The response body is empty.",
    response_class=Response,
    responses=errors(403, 415),
)
async def delete_session() -> Response:
    """Previously issued tokens remain valid until expiry or API key rotation."""
    response = Response(status_code=204)
    for name in (SESSION_COOKIE, SECURE_SESSION_COOKIE):
        response.delete_cookie(
            name,
            path="/",
            secure=name == SECURE_SESSION_COOKIE,
            httponly=True,
            samesite="strict",
        )
    return response


@router.get(
    "",
    summary="Check authentication",
    dependencies=[Depends(require_auth)],
    response_model=SessionStatus,
    responses=errors(401, 429, 503),
)
async def get_session(request: Request) -> SessionStatus:
    """Requires authentication. Reports how Hestia accepted the request (bearer key or
    session cookie). Signed-out callers get 401, never `authenticated: false`."""
    expires_at = request.state.session_expires_at
    return SessionStatus(
        authenticated=True,
        via="bearer" if expires_at is None else "cookie",
        expires_at=expires_at,
    )
