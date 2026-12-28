"""A service's own log, read on request with its `logs` command (D39)."""

import re
from dataclasses import dataclass

from hestia.services.driver_base import OperationError

LOG_TAIL_BYTES = 128 * 1024
# From the request to the answer, the wait for a command slot included.
LOG_TIMEOUT_S = 15.0

# Colours, cursor movement, window titles: a terminal's business.
_ESCAPES = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[ -/]*[0-~])"
)
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


@dataclass(frozen=True)
class LogRead:
    output: str
    # Older output was cut off.
    truncated: bool
    # Why the command failed; `output` may still hold what it printed.
    error: OperationError | None
    duration_s: float


def readable(raw: str, truncated: bool) -> str:
    """Terminal output as plain text. A line redrawn with carriage returns (a
    progress bar) keeps its last state, and a first line cut in half is left
    out."""
    if truncated:
        first, newline, rest = raw.partition("\n")
        raw = rest if newline else first
    text = _ESCAPES.sub("", raw)
    lines = []
    for line in text.split("\n"):
        drawn = [part for part in line.split("\r") if part.strip()]
        lines.append(_CONTROLS.sub("", drawn[-1]) if drawn else "")
    return "\n".join(lines).rstrip()
