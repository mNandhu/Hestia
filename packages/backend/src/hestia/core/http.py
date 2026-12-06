"""Shared checks for HTTP request framing."""

from starlette.datastructures import Headers


def has_request_body(headers: Headers) -> bool:
    """Check framing headers without reading from the ASGI receive channel."""
    content_length = headers.get("content-length", "").strip()
    return "transfer-encoding" in headers or (
        content_length.isdecimal() and bool(content_length.strip("0"))
    )
