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

import hmac
import math
from collections import OrderedDict
from collections.abc import Callable
from time import monotonic

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from hestia.api.errors import ApiError
from hestia.services.runtime import get_runtime
from hestia.services.session_tokens import (
    SECURE_SESSION_COOKIE,
    SESSION_COOKIE,
    verify_session_token,
)

_bearer = HTTPBearer(
    scheme_name="Hestia API key",
    description="Enter the value of `HESTIA_API_KEY`.",
    auto_error=False,
)


class AuthRateLimiter:
    """Five key guesses per minute per client IP, with a burst of five.

    Every login attempt spends one; on other management routes a wrong
    bearer key spends one, and a limited IP gets 429 before
    its credentials are even checked (else a correct guess would still answer
    200 and the limit would stop nothing)."""

    _CAPACITY = 5
    _REFILL_S = 60 / _CAPACITY

    def __init__(self, *, clock: Callable[[], float] = monotonic, max_ips: int = 4096):
        self.clock = clock
        self._max_ips = max_ips
        self._buckets: OrderedDict[str | None, tuple[float, float]] = OrderedDict()

    def consume(self, ip: str | None) -> int | None:
        """Spend one attempt or return the seconds until the next attempt."""
        now = self.clock()
        tokens, updated_at = self._buckets.pop(ip, (self._CAPACITY, now))
        tokens = min(self._CAPACITY, tokens + (now - updated_at) / self._REFILL_S)
        retry_after = None
        if tokens >= 1:
            tokens -= 1
        else:
            retry_after = math.ceil((1 - tokens) * self._REFILL_S)
        self._buckets[ip] = (tokens, now)
        if len(self._buckets) > self._max_ips:
            self._buckets.popitem(last=False)
        return retry_after

    def retry_after(self, ip: str | None) -> int | None:
        """Like `consume`, but spends nothing."""
        tokens, updated_at = self._buckets.get(ip, (self._CAPACITY, self.clock()))
        tokens = min(
            self._CAPACITY, tokens + (self.clock() - updated_at) / self._REFILL_S
        )
        return None if tokens >= 1 else math.ceil((1 - tokens) * self._REFILL_S)


def session_cookie_name(request: Request) -> str:
    return SECURE_SESSION_COOKIE if request.url.scheme == "https" else SESSION_COOKIE


def configured_api_key(request: Request) -> bytes:
    key = get_runtime(request).settings.api_key
    value = key.get_secret_value() if key is not None else ""
    if not value.strip():
        raise ApiError(
            503, "auth_not_configured", "set HESTIA_API_KEY to use the management API"
        )
    return value.encode()


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def rate_limited(retry_after: int) -> ApiError:
    return ApiError(
        429,
        "rate_limited",
        "too many failed authentication attempts",
        headers={"Retry-After": str(retry_after)},
    )


def _rejected(request: Request, detail: str) -> ApiError:
    """A wrong API key was presented: charge the client's IP."""
    request.app.state.auth_rate_limiter.consume(_client_ip(request))
    return ApiError(401, "unauthorized", detail, headers={"WWW-Authenticate": "Bearer"})


async def require_auth(
    request: Request,
    bearer: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> None:
    key = configured_api_key(request)
    headers = request.headers.getlist("authorization")
    if headers:
        # Bearer only: session cookies are HMAC-signed (nothing to guess), and
        # charging them would lock out a dashboard polling with an expired one.
        retry_after = request.app.state.auth_rate_limiter.retry_after(
            _client_ip(request)
        )
        if retry_after is not None:
            raise rate_limited(retry_after)
        if (
            len(headers) == 1
            and bearer is not None
            and hmac.compare_digest(bearer.credentials.strip().encode(), key)
        ):
            request.state.session_expires_at = None
            return
        raise _rejected(request, "invalid API key")

    cookie = request.cookies.get(session_cookie_name(request))
    if cookie is not None:
        expires_at = verify_session_token(
            cookie, key, now=request.app.state.session_clock()
        )
        if expires_at is not None:
            request.state.session_expires_at = expires_at
            return
    raise ApiError(
        401,
        "unauthorized",
        "authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )
