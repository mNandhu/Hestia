import logging

from hestia.core.logging_setup import HestiaHandler, setup_logging


def test_setup_is_idempotent_and_owns_one_handler():
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        setup_logging("DEBUG")
        setup_logging("WARNING")
        ours = [h for h in root.handlers if isinstance(h, HestiaHandler)]
        assert len(ours) == 1
        assert root.level == logging.WARNING
    finally:
        root.handlers[:] = before
