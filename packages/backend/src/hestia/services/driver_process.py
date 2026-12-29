"""`driver: process` (D36): Hestia runs the service itself, as a child process
on its own machine (as llama-swap does). It knows exactly whether it runs,
ends it when idle, and takes it down with itself."""

import asyncio
import logging
from collections.abc import Callable, Mapping
from pathlib import Path

from hestia.services.child_process import die_with_parent, end_group
from hestia.services.command_runner import _resolve_executable
from hestia.services.driver_base import (
    DriverDefaults,
    Observation,
    ObserveResult,
    OperationError,
    remaining,
)
from hestia.services.driver_command import CommandDriver, command_env
from hestia.services.registry import Service

log = logging.getLogger(__name__)
# The services' own output, a line at a time, at debug.
output_log = logging.getLogger("hestia.process")

_LINE_LIMIT = 2000


class ProcessTable:
    """Children being ended, by service id. A config edit replaces an instance
    at once while its old child may still be going down on the same port: the
    new instance's start waits for it. One per runtime."""

    def __init__(self) -> None:
        self._ending: dict[str, set[asyncio.Task]] = {}

    def ending(self, service_id: str, task: asyncio.Task) -> None:
        tasks = self._ending.setdefault(service_id, set())
        tasks.add(task)

        def done(_: asyncio.Task) -> None:
            tasks.discard(task)
            if not tasks and self._ending.get(service_id) is tasks:
                del self._ending[service_id]

        task.add_done_callback(done)

    async def wait_ended(self, service_id: str) -> None:
        if tasks := self._ending.get(service_id):
            await asyncio.wait(set(tasks))


class _Child:
    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self.proc = proc
        self.stopping = False
        self.watch: asyncio.Task | None = None


class ProcessDriver(DriverDefaults):
    """`on_exit` is called when the child ends without being asked to. `run`,
    `env` and `ssh_agent` are lifecycle-key fields: fixed for the driver's
    life. `commands` runs the `idle_command`
    and fills in the arguments (D41) in effect at the start."""

    def __init__(
        self,
        definition: Callable[[], Service],
        commands: CommandDriver,
        table: ProcessTable,
        *,
        cwd: Path,
        environ: Mapping[str, str],
        on_exit: Callable[[OperationError], None] = lambda error: None,
    ) -> None:
        self._definition = definition
        self._commands = commands
        self._table = table
        self._cwd = cwd
        self._env = command_env(definition(), environ)
        self._on_exit = on_exit
        self._child: _Child | None = None
        self._exited: OperationError | None = None

    async def start(self, deadline: float) -> None:
        if self._child is not None:
            return  # still up (a start that was never ready, tried again)
        service = self._definition()
        assert service.run is not None
        loop = asyncio.get_running_loop()
        try:
            async with asyncio.timeout_at(loop.time() + remaining(deadline)):
                await self._table.wait_ended(service.id)
        except TimeoutError:
            raise OperationError(
                "command_timeout", "the previous process hasn't ended", spawned=False
            ) from None
        argv = self._commands.fill_in(service.run)
        executable = _resolve_executable(argv[0], self._env, self._cwd)
        self._exited = None
        try:
            proc = await asyncio.create_subprocess_exec(
                executable,
                *argv[1:],
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=self._env,
                cwd=self._cwd,
                start_new_session=True,
                preexec_fn=die_with_parent,
            )
        except (OSError, ValueError) as e:
            raise OperationError(
                "exec_failed", f"cannot execute {argv[0]!r}", spawned=False
            ) from e
        # No await since the process exists: a cancel can't lose it.
        child = self._child = _Child(proc)
        child.watch = asyncio.create_task(
            self._watch(child, service.id), name=f"hestia:{service.id}:process"
        )
        log.info("%s: process %d started", service.id, proc.pid)

    async def _watch(self, child: _Child, service_id: str) -> None:
        """Drain the output (a full pipe would block the service) until the
        process ends, then note how."""
        proc = child.proc
        reader = asyncio.create_task(_log_output(proc, service_id))
        try:
            code = await proc.wait()
            await end_group(proc, 0)  # whatever it left in its group
            await asyncio.wait({reader}, timeout=0.5)
        finally:
            reader.cancel()
        if self._child is child:
            self._child = None
        if child.stopping:
            log.info("%s: process %d ended", service_id, proc.pid)
            return
        last = reader.result() if reader.done() and not reader.cancelled() else ""
        log.warning(
            "%s: process %d ended by itself (exit %d)%s",
            service_id,
            proc.pid,
            code,
            f": {last}" if last else "",
        )
        self._exited = OperationError(
            "process_exited", "the process ended by itself", exit_code=code
        )
        self._on_exit(self._exited)

    async def stop(self) -> None:
        child = self._child
        if child is None:
            return
        await asyncio.shield(self._end(child))

    def _end(self, child: _Child) -> asyncio.Task:
        """End the child in a task of its own: a cancelled stop (shutdown)
        must not leave it running."""
        child.stopping = True
        service = self._definition()

        async def end() -> None:
            await end_group(child.proc, service.stop_confirm_s)
            if child.watch is not None:
                await asyncio.wait({child.watch})

        task = asyncio.create_task(end(), name=f"hestia:{service.id}:process-end")
        self._table.ending(service.id, task)
        return task

    async def idle(self) -> None:
        await self._commands.idle()

    async def status(self, deadline: float | None = None) -> ObserveResult | None:
        if self._child is not None:
            return ObserveResult(Observation.RUNNING, "status", "process running")
        code = None if self._exited is None else self._exited.exit_code
        return ObserveResult(
            Observation.STOPPED, "status", "no process", exit_code=code
        )

    def exited(self) -> OperationError | None:
        return self._exited if self._child is None else None

    async def aclose(self) -> None:
        if self._child is not None:
            await asyncio.shield(self._end(self._child))


async def _log_output(proc: asyncio.subprocess.Process, service_id: str) -> str:
    """Returns the last line that isn't empty."""
    assert proc.stdout is not None
    last, pending = "", b""
    while chunk := await proc.stdout.read(65536):
        *lines, pending = (pending + chunk).split(b"\n")
        pending = pending[-_LINE_LIMIT:]
        for raw in lines:
            text = raw[-_LINE_LIMIT:].decode(errors="replace").strip()
            if text:
                last = text
                output_log.debug("%s: %s", service_id, text)
    return pending.decode(errors="replace").strip() or last
