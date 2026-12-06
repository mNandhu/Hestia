"""One log format for the whole process. Idempotent."""

import logging

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


class HestiaHandler(logging.StreamHandler):
    """Marks the handler `setup_logging` installed, so it installs one only."""


class _NoSocketHandshakeLines(logging.Filter):
    """uvicorn logs each websocket handshake (`"WebSocket <path>?<query>"`)
    on `uvicorn.error` at INFO, query string included; `access_log=False`
    doesn't cover it. Hestia logs sockets itself (`hestia.access`)."""

    def filter(self, record: logging.LogRecord) -> bool:
        return '"WebSocket %s"' not in str(record.msg)


def setup_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    if not any(isinstance(h, HestiaHandler) for h in root.handlers):
        handler = HestiaHandler()
        handler.setFormatter(logging.Formatter(_FORMAT))
        root.addHandler(handler)
    root.setLevel(level.upper())
    # Their INFO/DEBUG lines include full outbound URLs, query strings and all
    # (which may carry tokens). Hestia logs its own requests (`hestia.access`).
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    uvicorn_error = logging.getLogger("uvicorn.error")
    if not any(isinstance(f, _NoSocketHandshakeLines) for f in uvicorn_error.filters):
        uvicorn_error.addFilter(_NoSocketHandshakeLines())
