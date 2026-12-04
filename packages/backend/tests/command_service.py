"""A `command` service driven by real tiny shell commands around a marker file.

start: appends a line to `starts` (so tests can count starts) and touches the
marker; stop removes it; status is `test -e marker` (exit 1 = stopped).
Readiness is `command`, so no HTTP probe ever reaches the fake upstream.

`start_gate` / `stop_gate` (a path) hold that command until the file exists, so a
test decides exactly when an operation finishes instead of racing a delay.
`stop_removes=False` makes stop exit 0 without taking the service down.
"""

import asyncio
import time
from pathlib import Path


class Marker:
    def __init__(self, tmp_path: Path, name: str = "cmd"):
        self.path = tmp_path / f"{name}.up"
        self.starts_file = tmp_path / f"{name}.starts"
        self.stops_file = tmp_path / f"{name}.stops"

    @property
    def up(self) -> bool:
        return self.path.exists()

    @property
    def starts(self) -> int:
        return _lines(self.starts_file)

    @property
    def stops(self) -> int:
        return _lines(self.stops_file)

    def service(
        self,
        *,
        start_delay_s: float = 0,
        start_exit: int = 0,
        start_gate: Path | None = None,
        stop_gate: Path | None = None,
        stop_removes: bool = True,
        **overrides,
    ) -> dict:
        start = f'echo x >> "$1"; sleep {start_delay_s}; ' + _wait_for_file(start_gate)
        start += (
            'touch "$2"'
            if start_exit == 0
            else f"echo secret-output; exit {start_exit}"
        )
        stop = 'echo x >> "$1"; ' + _wait_for_file(stop_gate)
        stop += 'rm -f "$2"' if stop_removes else "echo secret-tail"
        return {
            "upstream": "http://cmd.test",
            "driver": "command",
            "readiness": "command",
            "start": ["sh", "-c", start, "sh", str(self.starts_file), str(self.path)],
            "stop": ["sh", "-c", stop, "sh", str(self.stops_file), str(self.path)],
            "status": ["test", "-e", str(self.path)],
            "stopped_exit_codes": [1],
            "start_timeout_s": 5,
            "stop_confirm_s": 1,
            "command_timeout_s": 5,
            **overrides,
        }


def _wait_for_file(gate: Path | None) -> str:
    if gate is None:
        return ""
    return f'while [ ! -e "{gate}" ]; do sleep 0.02; done; '


def _lines(p: Path) -> int:
    return len(p.read_text().splitlines()) if p.exists() else 0


async def wait_for(cond, timeout_s: float = 3.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not cond():
        assert time.monotonic() < deadline, "condition not met in time"
        await asyncio.sleep(0.01)
