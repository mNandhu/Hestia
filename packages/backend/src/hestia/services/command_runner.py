"""Run lifecycle commands with bounded concurrency, output and cleanup."""

import asyncio
import os
import shutil
import signal
import stat
import time
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import (
    AsyncExitStack,
    asynccontextmanager,
    nullcontext,
    suppress,
)
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal

from hestia.services.driver_base import OperationError

CommandPurpose = Literal["start", "stop", "status", "idle", "logs", "choose"]

_TAIL_BYTES = 16 * 1024
_DRAIN_S = 0.5
_INSTALL_HINTS = {
    "ansible-playbook": "run uv tool install ansible-core or pipx install ansible-core",
    "ssh": "install openssh-client",
    "docker": "install the Docker CLI",
    "systemctl": "install systemd",
    "tmux": "install tmux",
    "sshpass": "install sshpass",
}


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    output_tail: str
    duration_ms: float
    # The command printed more than the tail holds.
    truncated: bool = False
    # With `split_stderr`; otherwise it is part of `output_tail`.
    stderr_tail: str = ""


def _missing(executable: str) -> OperationError:
    hint = _INSTALL_HINTS.get(
        Path(executable).name, "install the executable or check its path"
    )
    return OperationError(
        "executable_not_found",
        f"executable {executable!r} not found",
        hint=hint,
        spawned=False,
    )


def _resolve_executable(executable: str, env: dict[str, str], cwd: Path) -> str:
    try:
        cwd = cwd.absolute()
        if "/" in executable:
            path = os.path.join(cwd, executable)
            if stat.S_ISREG(os.stat(path).st_mode) and os.access(path, os.X_OK):
                return path
            raise OperationError(
                "exec_failed", f"cannot execute {executable!r}", spawned=False
            )

        # Relative PATH entries (including empty components) are relative to
        # the child's working directory.
        search_path = env["PATH"]
        if search_path:
            search_path = os.pathsep.join(
                os.path.join(cwd, entry) for entry in search_path.split(os.pathsep)
            )
        found = shutil.which(executable, path=search_path)
        if found is not None:
            return found
    except (FileNotFoundError, NotADirectoryError):
        pass
    except (OSError, ValueError) as exc:
        raise OperationError(
            "exec_failed", f"cannot execute {executable!r}", spawned=False
        ) from exc
    raise _missing(executable)


def find_missing_executable(
    argv: Sequence[str], env: dict[str, str], cwd: Path
) -> OperationError | None:
    """Report a missing or unusable executable without running a probe."""
    try:
        _resolve_executable(argv[0], env, cwd)
    except OperationError as exc:
        return exc
    return None


class _OutputTail(asyncio.Protocol):
    def __init__(self, limit: int) -> None:
        self._limit = limit
        self.truncated = False
        self._data = bytearray()
        self._closed = asyncio.Event()

    @property
    def eof(self) -> bool:
        return self._closed.is_set()

    def data_received(self, data: bytes) -> None:
        self._data.extend(data[-self._limit :])
        dropped = len(data) > self._limit or len(self._data) > self._limit
        self.truncated = self.truncated or dropped
        del self._data[: max(0, len(self._data) - self._limit)]

    on_lost: Callable[[], None] | None = None

    def connection_lost(self, exc: Exception | None) -> None:
        self._closed.set()
        if self.on_lost is not None:
            self.on_lost()

    async def finish(self) -> str:
        with suppress(TimeoutError):
            async with asyncio.timeout(_DRAIN_S):
                await self._closed.wait()
        return self._data.decode(errors="replace")


_Pipe = tuple[BinaryIO, _OutputTail]


async def _finish(pipes: Sequence[_Pipe]) -> list[str]:
    return list(await asyncio.gather(*(output.finish() for _, output in pipes)))


# A timed-out command gets SIGTERM, then this grace before SIGKILL (D20).
KILL_GRACE_S = 5.0


class CommandRunner:
    def __init__(
        self, max_concurrent: int, *, kill_grace_s: float = KILL_GRACE_S
    ) -> None:
        if max_concurrent < 2:
            raise ValueError("max_concurrent must leave one slot for stops")
        self._all_slots = asyncio.Semaphore(max_concurrent)
        self._non_stop_slots = asyncio.Semaphore(max_concurrent - 1)
        self._kill_grace_s = kill_grace_s
        # Read ends kept open after a command exited because a background child
        # it launched still holds the write end (see `_run`).
        self._lingering: set[asyncio.ReadTransport] = set()

    def close(self) -> None:
        """Close read ends still held for background children (shutdown)."""
        for transport in list(self._lingering):
            transport.close()
        self._lingering.clear()

    async def run(
        self,
        argv: Sequence[str],
        *,
        env: dict[str, str],
        cwd: Path,
        timeout_s: float,
        purpose: CommandPurpose,
        deadline: float | None = None,
        tail_bytes: int = _TAIL_BYTES,
        split_stderr: bool = False,
    ) -> CommandResult:
        """Run `argv` once a command slot is free, for at most `timeout_s`
        from getting the slot.

        `deadline` (a `time.monotonic()` time) bounds the whole call: the wait
        for a slot, setup, spawn and the run itself. Past it the command is
        ended like any timed-out one (SIGTERM, grace, SIGKILL), so the call
        returns by the deadline plus the kill grace. A start passes its start
        deadline (D21), a status look its look's deadline.

        A `command_timeout` with `spawned=False` means the command never ran
        (no slot or no time left before it could be launched).

        `split_stderr` keeps what the command prints to stderr apart, for one
        whose stdout is read by Hestia."""
        async with AsyncExitStack() as slots:
            try:
                async with _until(deadline):
                    if purpose != "stop":
                        await slots.enter_async_context(self._non_stop_slots)
                    await slots.enter_async_context(self._all_slots)
            except TimeoutError:
                raise OperationError(
                    "command_timeout",
                    "no command slot free before the deadline",
                    spawned=False,
                ) from None
            # One absolute end for setup, spawn and the run.
            end = time.monotonic() + timeout_s
            if deadline is not None:
                end = min(end, deadline)
            return await self._run(argv, env, cwd, end, tail_bytes, split_stderr)

    async def _run(
        self,
        argv: Sequence[str],
        env: dict[str, str],
        cwd: Path,
        end: float,
        tail_bytes: int,
        split_stderr: bool,
    ) -> CommandResult:
        started = time.monotonic()
        _check_time_left(end)
        executable = _resolve_executable(argv[0], env, cwd)
        try:
            async with AsyncExitStack() as stack:
                pipes = [await stack.enter_async_context(self._pipe(tail_bytes))]
                if split_stderr:
                    pipes.append(
                        await stack.enter_async_context(self._pipe(tail_bytes))
                    )
                exit_code, tails = await self._execute(
                    argv, executable, env, cwd, end, pipes
                )
        except (OSError, ValueError) as exc:
            # Setup or spawn failed: nothing ran.
            raise OperationError(
                "exec_failed", f"cannot execute {argv[0]!r}", spawned=False
            ) from exc
        duration_ms = (time.monotonic() - started) * 1000
        return CommandResult(
            exit_code, tails[0], duration_ms, pipes[0][1].truncated, "".join(tails[1:])
        )

    @asynccontextmanager
    async def _pipe(self, tail_bytes: int) -> AsyncIterator[_Pipe]:
        """The write end of a pipe for a command's output, and its tail."""
        # asyncio's subprocess wait can wait for its output pipes to close.
        # Own the pipe separately so descendants cannot delay command exit.
        output = _OutputTail(tail_bytes)
        transport: asyncio.ReadTransport | None = None
        read_fd, write_fd = os.pipe()
        read_pipe = os.fdopen(read_fd, "rb")
        try:
            with os.fdopen(write_fd, "wb") as write_pipe:
                loop = asyncio.get_running_loop()
                transport, _ = await loop.connect_read_pipe(lambda: output, read_pipe)
                yield write_pipe, output
        finally:
            self._release_pipe(read_pipe, transport, output)

    def _release_pipe(
        self,
        read_pipe: BinaryIO,
        transport: asyncio.ReadTransport | None,
        output: _OutputTail,
    ) -> None:
        if transport is None:
            read_pipe.close()
        elif output.eof:
            transport.close()
        else:
            # A background child (`srv &`, `nohup srv &`) inherited the write
            # end. Closing the read end would SIGPIPE it on its next log line,
            # killing the service we just started. Keep reading (into the
            # bounded tail, then dropped) until it closes on its own.
            self._lingering.add(transport)
            output.on_lost = lambda: self._lingering.discard(transport)

    async def _execute(
        self,
        argv: Sequence[str],
        executable: str,
        env: dict[str, str],
        cwd: Path,
        end: float,
        pipes: Sequence[_Pipe],
    ) -> tuple[int, list[str]]:
        """The exit code and what each of `pipes` (stdout, then stderr if it
        is kept apart) got."""
        _check_time_left(end)  # setup may have used it up: never launch then
        # `_spawn` checks `end` again when it runs: the loop may stall before
        # the task gets to create the process.
        spawn = asyncio.create_task(
            _spawn(argv, executable, env, cwd, end, [write for write, _ in pipes])
        )
        cleanup = None
        try:
            try:
                async with _until(end):
                    # Spawn is shielded: past `end` it still completes, and the
                    # cleanup below ends whatever it launched.
                    process = await asyncio.shield(spawn)
                    exit_code = await process.wait()
            except TimeoutError:
                cleanup = asyncio.create_task(self._terminate_after_spawn(spawn))
                await asyncio.shield(cleanup)
                raise OperationError(
                    "command_timeout",
                    "command timed out",
                    output_tail="".join(await _finish(pipes)),
                    spawned=_spawned(spawn),
                ) from None
            return exit_code, await _finish(pipes)
        except asyncio.CancelledError:
            if cleanup is None and _exited(spawn):
                # The command already finished (we were in the output drain):
                # its group now holds only what it launched. Leave that alone.
                raise
            # Keep track of the child even if cancellation arrived during spawn.
            if cleanup is None:
                cleanup = asyncio.create_task(self._terminate_after_spawn(spawn))
            while not cleanup.done():
                with suppress(asyncio.CancelledError):
                    await asyncio.shield(cleanup)
            cleanup.result()
            raise

    async def _terminate_after_spawn(
        self, spawn: asyncio.Task[asyncio.subprocess.Process]
    ) -> None:
        try:
            process = await spawn
        except (OSError, ValueError, OperationError):
            return  # nothing was launched
        await self._terminate_group(process)

    async def _terminate_group(self, process: asyncio.subprocess.Process) -> None:
        # The leader may exit during grace while descendants still need SIGKILL.
        # PermissionError: every member left runs as another user; nothing we
        # can do, and it must not mask the timeout or the cancellation.
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, signal.SIGTERM)
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._kill_grace_s
            while (remaining := deadline - loop.time()) > 0:
                os.killpg(process.pid, 0)
                await asyncio.sleep(min(0.02, remaining))
            os.killpg(process.pid, signal.SIGKILL)
        await process.wait()


def _until(deadline: float | None):
    """`asyncio.timeout_at` for a `time.monotonic()` deadline (None: no bound)."""
    if deadline is None:
        return nullcontext()
    loop = asyncio.get_running_loop()
    return asyncio.timeout_at(loop.time() + (deadline - time.monotonic()))


def _check_time_left(end: float) -> None:
    if time.monotonic() >= end:
        raise OperationError(
            "command_timeout", "no time left before the deadline", spawned=False
        )


def _spawned(spawn: asyncio.Task[asyncio.subprocess.Process]) -> bool:
    """False only if the spawn certainly failed (nothing was launched)."""
    return not (spawn.done() and (spawn.cancelled() or spawn.exception() is not None))


def _exited(spawn: asyncio.Task[asyncio.subprocess.Process]) -> bool:
    if not spawn.done() or spawn.cancelled() or spawn.exception() is not None:
        return False
    return spawn.result().returncode is not None


async def _spawn(
    argv: Sequence[str],
    executable: str,
    env: dict[str, str],
    cwd: Path,
    end: float,
    write_pipes: Sequence[BinaryIO],
) -> asyncio.subprocess.Process:
    with write_pipes[0], write_pipes[-1]:
        # No await between this check and the fork inside
        # `create_subprocess_exec`: past `end`, nothing is launched.
        _check_time_left(end)
        return await asyncio.create_subprocess_exec(
            *argv,
            executable=executable,
            env=env,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=write_pipes[0],
            stderr=(
                write_pipes[1] if len(write_pipes) > 1 else asyncio.subprocess.STDOUT
            ),
            start_new_session=True,
        )
