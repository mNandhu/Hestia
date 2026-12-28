"""Processes Hestia keeps as its own children (tunnels, `driver: process`):
each leads a process group, which is ended with it, and dies with Hestia."""

import asyncio
import ctypes
import os
import signal
import sys
from contextlib import suppress

_PR_SET_PDEATHSIG = 1


async def end_group(proc: asyncio.subprocess.Process, grace_s: float) -> None:
    """SIGTERM the command's process group, then SIGKILL after a grace, or at
    once if this is cancelled meanwhile (shutdown): never leave it running."""
    if proc.returncode is not None:
        _signal_group(proc.pid, signal.SIGKILL)  # leftovers of an exited leader
        return
    _signal_group(proc.pid, signal.SIGTERM)
    try:
        async with asyncio.timeout(grace_s):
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
    """In the child, before exec: a Hestia that crashes takes the group's
    leader with it (Linux; the event loop's thread is the parent), so a
    restart doesn't find its port still taken. Cleared by a setuid exec."""
    if _prctl is not None:
        _prctl(_PR_SET_PDEATHSIG, signal.SIGTERM)


# `preexec_fn` for such a child.
die_with_parent = _die_with_parent if _prctl is not None else None
