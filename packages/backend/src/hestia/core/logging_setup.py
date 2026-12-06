"""One log format for the whole process. Idempotent."""

import logging

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


class HestiaHandler(logging.StreamHandler):
    """Marks the handler `setup_logging` installed, so it installs one only."""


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
