"""Version 1 sessions are unpadded base64url of a signed binary payload.

The payload is a version byte, a big-endian float64 Unix expiry in seconds,
and a 16-byte nonce, followed by a 32-byte HMAC-SHA256 tag over the payload.
"""

import base64
import hmac
import math
import re
import struct

# The dashboard session cookie: the plain name over HTTP, the `__Host-` one
# over HTTPS. Cookies ignore ports, so browsers also send these to the proxy
# listener; the proxy strips them both ways (`proxy_stream`).
SESSION_COOKIE = "hestia_session"
SECURE_SESSION_COOKIE = "__Host-hestia_session"
SESSION_COOKIE_NAMES = frozenset({SESSION_COOKIE, SECURE_SESSION_COOKIE})

NONCE_SIZE = 16
_VERSION = 1
_PAYLOAD = struct.Struct(f"!Bd{NONCE_SIZE}s")
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{76}")


def _sign(key: bytes, payload: bytes) -> bytes:
    signing_key = hmac.digest(key, b"hestia-session-v1", "sha256")
    return hmac.digest(signing_key, payload, "sha256")


def issue_session_token(key: bytes, *, now: float, ttl_s: float, nonce: bytes) -> str:
    if len(nonce) != NONCE_SIZE:
        raise ValueError(f"session nonce must be {NONCE_SIZE} bytes")
    payload = _PAYLOAD.pack(_VERSION, now + ttl_s, nonce)
    return base64.urlsafe_b64encode(payload + _sign(key, payload)).decode("ascii")


def verify_session_token(token: str, key: bytes, *, now: float) -> float | None:
    """Return the expiry of an authentic, unexpired session."""
    if _TOKEN_PATTERN.fullmatch(token) is None:
        return None
    raw = base64.urlsafe_b64decode(token)
    payload, tag = raw[: _PAYLOAD.size], raw[_PAYLOAD.size :]
    if not hmac.compare_digest(tag, _sign(key, payload)):
        return None
    version, expires_at, _ = _PAYLOAD.unpack(payload)
    if version == _VERSION and math.isfinite(expires_at) and now < expires_at:
        return expires_at
    return None
