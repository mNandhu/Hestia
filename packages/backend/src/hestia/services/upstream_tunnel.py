"""Tunnels (D30): a command Hestia keeps running for a service, e.g.
`ssh -N -L 127.0.0.1:17670:127.0.0.1:7670 gpu-box`, so the upstream can stay
bound to loopback on its own host. The service's upstream names the tunnel's
local end.

The tunnel lives as long as its instance: the runtime starts `run()` when the
instance is installed and cancels it when the instance is gone (replaced and
idle, removed, or shutdown). It is not part of the cold/ready state machine:
a `command` service's start and stop don't touch it, and its readiness probe
goes through it (an HTTP probe: a tunnel's local port accepts even when the
far end is down, which is why `readiness: tcp` is refused with a tunnel).

When the command exits it is started again, after a pause that doubles from
1 s up to 30 s while it keeps failing quickly. "Up" means its local port
accepted a connection since it was (re)started; requests wait for that, up to
their connect timeout (`wait_up`).
"""

import asyncio
import ctypes
import logging
import os
import signal
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path

from hestia.services.command_runner import _resolve_executable
from hestia.services.driver_base import OperationError

log = logging.getLogger(__name__)

_POLL_S = 0.2
# Once up, how often the local end is checked again.
_RECHECK_S = 5.0
_BACKOFF_MIN_S = 1.0
_BACKOFF_MAX_S = 30.0
# A run that lasted this long was healthy: the next failure starts over at 1 s.
_HEALTHY_S = 60.0
_KILL_GRACE_S = 3.0
_TAIL_BYTES = 2048
_PR_SET_PDEATHSIG = 1


class Tunnel:
    def __init__(
        self,
        service_id: str,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: Path,
        host: str,
        port: int,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.service_id = service_id
        self._argv = list(argv)
        self._env = dict(env)
        self._cwd = cwd
        self._host = host
        self._port = port
        self._on_change = on_change
        self._up = asyncio.Event()
        # When it last came up or went down (or was built).
        self._since = time.monotonic()
        # Why it isn't up; None while it is, and before the first failure. Shown
        # in the service view, so never the command's output (D16): that's logged.
        self.last_error: str | None = None

    @property
    def up(self) -> bool:
        return self._up.is_set()

    def age_s(self) -> float:
        """Seconds since it last came up or went down."""
        return time.monotonic() - self._since

    def _set(self, up: bool, error: str | None) -> None:
        """Report only what differs: a tunnel retrying with the same error
        every few seconds isn't news."""
        if up is self.up and error == self.last_error:
            return
        if up is not self.up:
            self._since = time.monotonic()
        self.last_error = error
        if up:
            self._up.set()
        else:
            self._up.clear()
        if self._on_change is not None:
            self._on_change()

    async def wait_up(self, timeout_s: float) -> bool:
        """Wait until the local end accepts, at most `timeout_s` (the caller
        then connects with its own connect timeout)."""
        if self._up.is_set():
            return True
        with suppress(TimeoutError):
            async with asyncio.timeout(timeout_s):
                await self._up.wait()
        return self._up.is_set()

    async def run(self) -> None:
        """Keep the command running until cancelled."""
        backoff = _BACKOFF_MIN_S
        while True:
            started = time.monotonic()
            output = ""
            try:
                error, output = await self._run_once()
            except OperationError as e:
                error = str(e) + (f" ({e.hint})" if e.hint else "")
            except BaseException:
                self._up.clear()  # cancelled: nobody is told
                raise
            self._set(False, error)
            ran = time.monotonic() - started
            if ran >= _HEALTHY_S:
                backoff = _BACKOFF_MIN_S
            log.warning(
                "%s: tunnel ended after %.0f s: %s%s; again in %.0f s",
                self.service_id,
                ran,
                error,
                f": {output}" if output else "",
                backoff,
            )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, _BACKOFF_MAX_S)

    async def _run_once(self) -> tuple[str, str]:
        """One run of the command. Returns why it ended and the last line it
        wrote to stderr (for the log only)."""
        executable = _resolve_executable(self._argv[0], self._env, self._cwd)
        try:
            proc = await asyncio.create_subprocess_exec(
                executable,
                *self._argv[1:],
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                env=self._env,
                cwd=self._cwd,
                # Its own process group: a cancel ends whatever it started too.
                start_new_session=True,
                preexec_fn=_die_with_parent if _prctl is not None else None,
            )
        except OSError as e:
            raise OperationError(
                "exec_failed", f"cannot run the tunnel: {e}", spawned=False
            ) from e
        tail = bytearray()

        async def read_stderr() -> None:
            assert proc.stderr is not None
            while chunk := await proc.stderr.read(4096):
                tail.extend(chunk)
                del tail[:-_TAIL_BYTES]

        reader = asyncio.ensure_future(read_stderr())
        watcher = asyncio.ensure_future(self._watch_up(proc))
        try:
            code = await proc.wait()
        finally:
            watcher.cancel()
            try:
                # Also after a normal exit: what it started may linger in its group.
                await _end_group(proc)
                # A grandchild (ProxyJump's ssh) may hold stderr open: don't wait
                # long, and never swallow a cancel here (it would loop again).
                await asyncio.wait({reader}, timeout=0.5)
            finally:
                reader.cancel()
        lines = tail.decode(errors="replace").strip().splitlines()
        return f"exit {code}", lines[-1] if lines else ""

    async def _watch_up(self, proc: asyncio.subprocess.Process) -> None:
        """While the command runs: poll the local end until it accepts, then
        keep checking now and then (a forward that failed to bind may have
        found another process's listener, which can go away)."""
        while proc.returncode is None:
            try:
                _, writer = await asyncio.open_connection(self._host, self._port)
            except OSError:
                if self._up.is_set():
                    log.warning(
                        "%s: tunnel's local end stopped accepting", self.service_id
                    )
                    self._set(False, "its local end stopped accepting connections")
                await asyncio.sleep(_POLL_S)
                continue
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()
            if proc.returncode is None and not self._up.is_set():
                self._set(True, None)
                log.info("%s: tunnel up", self.service_id)
            await asyncio.sleep(_RECHECK_S)


async def _end_group(proc: asyncio.subprocess.Process) -> None:
    """SIGTERM the command's process group, then SIGKILL after a grace, or at
    once if this is cancelled meanwhile (shutdown): never leave it running."""
    if proc.returncode is not None:
        _signal_group(proc.pid, signal.SIGKILL)  # leftovers of an exited leader
        return
    _signal_group(proc.pid, signal.SIGTERM)
    try:
        async with asyncio.timeout(_KILL_GRACE_S):
            await proc.wait()
    except TimeoutError:
        _signal_group(proc.pid, signal.SIGKILL)
        await proc.wait()
    except asyncio.CancelledError:
        _signal_group(proc.pid, signal.SIGKILL)
        raise


def _signal_group(pgid: int, sig: int) -> None:
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, sig)


def _find_prctl():
    # Looked up here, in the parent: the forked child (other threads may hold
    # the loader's lock) must only call it.
    if sys.platform != "linux":
        return None
    try:
        return ctypes.CDLL(None, use_errno=True).prctl
    except (OSError, AttributeError):
        return None


_prctl = _find_prctl()


def _die_with_parent() -> None:
    """In the child, before exec: a Hestia that crashes takes its tunnel's
    leader with it (Linux; the event loop's thread is the parent), so a
    restart doesn't find its port still taken. Cleared by a setuid exec."""
    if _prctl is not None:
        _prctl(_PR_SET_PDEATHSIG, signal.SIGTERM)
