"""The upstream HTTP client, and shared checks for HTTP request framing."""

import ssl
from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx
from starlette.datastructures import Headers


def upstream_client(
    transport: httpx.AsyncBaseTransport | None = None,
    verify: ssl.SSLContext | bool = True,
) -> httpx.AsyncClient:
    """A client for upstream hops. trust_env=False: a gateway must not route
    through HTTP(S)_PROXY from its env. timeout=None: each request sets its
    Service's own timeouts. cookies: a client is shared by all callers, so it
    must never store upstream Set-Cookie (it would replay one caller's session
    for another); cookies still pass through as plain headers both ways."""
    return httpx.AsyncClient(
        transport=transport,
        verify=verify,
        trust_env=False,
        timeout=None,
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
    )


def has_request_body(headers: Headers) -> bool:
    """Check framing headers without reading from the ASGI receive channel."""
    content_length = headers.get("content-length", "").strip()
    return "transfer-encoding" in headers or (
        content_length.isdecimal() and bool(content_length.strip("0"))
    )
