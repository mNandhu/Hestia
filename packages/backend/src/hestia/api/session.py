"""Exchange the API key for a dashboard session, inspect it, and log out (D26)."""

import hmac
import math
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, SecretStr

from hestia.api.auth import (
    SECURE_SESSION_COOKIE,
    SESSION_COOKIE,
    configured_api_key,
    require_auth,
    session_cookie_name,
)
from hestia.api.errors import ApiError, errors
from hestia.services.runtime import get_runtime
from hestia.services.session_tokens import NONCE_SIZE, issue_session_token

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
    client_ip = request.client.host if request.client else None
    retry_after = request.app.state.auth_rate_limiter.consume(client_ip)
    if retry_after is not None:
        raise ApiError(
            429,
            "rate_limited",
            "too many login attempts",
            headers={"Retry-After": str(retry_after)},
        )
    if not hmac.compare_digest(login.key.get_secret_value().encode(), key):
        raise ApiError(401, "invalid_key", "invalid API key")

    token = issue_session_token(
        key,
        now=request.app.state.session_clock(),
        ttl_s=ttl_s,
        nonce=secrets.token_bytes(NONCE_SIZE),
    )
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
