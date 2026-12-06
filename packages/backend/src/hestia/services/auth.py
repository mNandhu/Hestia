"""Management API key checks, shared attempt budget, and session issuance (D26)."""

import hmac
import math
import secrets
from collections import OrderedDict
from collections.abc import Callable
from time import monotonic

from pydantic import SecretStr

from hestia.services.session_tokens import (
    NONCE_SIZE,
    issue_session_token,
    verify_session_token,
)


class AuthNotConfigured(Exception):
    """No non-blank API key is configured."""


class InvalidKey(Exception):
    """The supplied API key did not match."""


class AuthenticationRequired(Exception):
    """No valid session token was supplied."""


class AuthRateLimited(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after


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


def configured_api_key(key: SecretStr | None) -> bytes:
    value = key.get_secret_value() if key is not None else ""
    if not value.strip():
        raise AuthNotConfigured
    return value.encode()


def authenticate_bearer(
    credentials: str | None,
    key: bytes,
    limiter: AuthRateLimiter,
    client_ip: str | None,
) -> None:
    retry_after = limiter.retry_after(client_ip)
    if retry_after is not None:
        raise AuthRateLimited(retry_after)
    if credentials is None or not hmac.compare_digest(
        credentials.strip().encode(), key
    ):
        limiter.consume(client_ip)
        raise InvalidKey


def authenticate_cookie(
    token: str | None, key: bytes, clock: Callable[[], float]
) -> float:
    if token is not None:
        expires_at = verify_session_token(token, key, now=clock())
        if expires_at is not None:
            return expires_at
    raise AuthenticationRequired


def sign_in(
    submitted_key: SecretStr,
    key: bytes,
    limiter: AuthRateLimiter,
    client_ip: str | None,
    *,
    ttl_s: float,
    clock: Callable[[], float],
) -> str:
    retry_after = limiter.consume(client_ip)
    if retry_after is not None:
        raise AuthRateLimited(retry_after)
    if not hmac.compare_digest(submitted_key.get_secret_value().encode(), key):
        raise InvalidKey
    return issue_session_token(
        key, now=clock(), ttl_s=ttl_s, nonce=secrets.token_bytes(NONCE_SIZE)
    )
