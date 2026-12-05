import base64
import hmac
import struct

import pytest

from hestia.services.session_tokens import issue_session_token, verify_session_token

KEY = b"test-key"
NOW = 1_800_000_000.25
TTL = 60.5
NONCE = bytes(range(16))


def test_token_round_trip_and_expiry():
    token = issue_session_token(KEY, now=NOW, ttl_s=TTL, nonce=NONCE)
    expires_at = NOW + TTL
    assert verify_session_token(token, KEY, now=expires_at - 0.01) == expires_at
    assert verify_session_token(token, KEY, now=expires_at) is None
    assert verify_session_token(token, b"rotated-key", now=NOW) is None
    other = issue_session_token(KEY, now=NOW, ttl_s=TTL, nonce=b"\xff" * 16)
    assert token != other


def test_token_rejects_tampering():
    token = issue_session_token(KEY, now=NOW, ttl_s=TTL, nonce=NONCE)
    raw = bytearray(base64.urlsafe_b64decode(token))
    raw[1] ^= 1
    tampered = base64.urlsafe_b64encode(raw).decode("ascii")
    assert verify_session_token(tampered, KEY, now=NOW) is None


@pytest.mark.parametrize("token", ["", "a" * 75, "a" * 77, "é" * 76, "/" * 76])
def test_token_rejects_malformed_input(token):
    assert verify_session_token(token, KEY, now=NOW) is None


@pytest.mark.parametrize(
    ("version", "expiry"), [(2, NOW + TTL), (1, float("nan")), (1, float("inf"))]
)
def test_token_rejects_unsupported_version_or_invalid_expiry_even_if_signed(
    version, expiry
):
    payload = struct.pack("!Bd16s", version, expiry, NONCE)
    signing_key = hmac.digest(KEY, b"hestia-session-v1", "sha256")
    tag = hmac.digest(signing_key, payload, "sha256")
    token = base64.urlsafe_b64encode(payload + tag).decode("ascii")
    assert verify_session_token(token, KEY, now=NOW) is None
