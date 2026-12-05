"""Exchange the API key for a dashboard session, inspect it, and log out (D26)."""

import hmac
import math
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, SecretStr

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
    key: SecretStr


class SessionStatus(BaseModel):
    authenticated: Literal[True]
    via: Literal["bearer", "cookie"]
    expires_at: float | None


@router.post(
    "",
    status_code=204,
    response_class=Response,
    responses=errors(401, 403, 415, 422, 429, 503),
)
async def create_session(login: SessionLogin, request: Request) -> Response:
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


@router.delete("", status_code=204, response_class=Response, responses=errors(403, 415))
async def delete_session() -> Response:
    """Clear the cookies. A stateless token remains valid until it expires or the API key rotates."""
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
    dependencies=[Depends(require_auth)],
    response_model=SessionStatus,
    responses=errors(401, 503),
)
async def get_session(request: Request) -> SessionStatus:
    expires_at = request.state.session_expires_at
    return SessionStatus(
        authenticated=True,
        via="bearer" if expires_at is None else "cookie",
        expires_at=expires_at,
    )
