"""Lifecycle driver for configured start, stop and status commands."""

import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Literal

from hestia.services.command_runner import (
    CommandResult,
    CommandRunner,
    find_missing_executable,
)
from hestia.services.driver_base import (
    DriverDefaults,
    Observation,
    ObserveResult,
    OperationError,
)
from hestia.services.registry import Service, fill_in

# The `choose` command's time, within the start's (D43).
CHOOSE_TIMEOUT_S = 15.0


def command_env(service: Service, environ: Mapping[str, str]) -> dict[str, str]:
    """The environment a service's commands (and its tunnel) run with: a
    minimal base, the `env:` names it lists and, with `ssh_agent`, the agent."""
    env = {
        "PATH": environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": environ["HOME"] if "HOME" in environ else str(Path.home()),
        "LANG": environ.get("LANG", "C.UTF-8"),
    }
    env.update({name: environ[name] for name in service.env})
    if service.ssh_agent and "SSH_AUTH_SOCK" in environ:
        env["SSH_AUTH_SOCK"] = environ["SSH_AUTH_SOCK"]
    return env


class CommandDriver(DriverDefaults):
    """`definition()` is the instance's current Service (D19), read whenever a
    command runs, so a tuning edit (e.g. `command_timeout_s`) applies to the
    next command. The argv, `env:` grants and `ssh_agent` are lifecycle-key
    fields: an edit to them builds a new instance, so `env` is fixed here."""

    def __init__(
        self,
        definition: Callable[[], Service],
        runner: CommandRunner,
        *,
        cwd: Path,
        environ: Mapping[str, str] = os.environ,
        values: Callable[[], Mapping[str, str]] = dict,
    ) -> None:
        self._definition = definition
        service = definition()
        self._runner = runner
        self._cwd = cwd
        self._env = command_env(service, environ)
        # What `{name}` stands for in the commands: the node in use (D40) and
        # the arguments (D41), read whenever a command runs.
        self._values = values

    def fill_in(self, argv: list[str]) -> list[str]:
        """`argv` as it runs now."""
        return fill_in(argv, self._values())

    async def start(self, deadline: float) -> None:
        # The start command shares the start budget (D21): past `deadline` it
        # is ended like a timed-out command, even if command_timeout_s is longer.
        await self._change("start", deadline)

    async def stop(self) -> None:
        await self._change("stop", None)

    async def idle(self) -> None:
        await self._change("idle", None)

    async def choose(
        self, deadline: float | None, runner: CommandRunner | None = None
    ) -> CommandResult:
        """Run the `choose` command (D43), on another `runner` if given."""
        argv = self._definition().choose
        assert argv is not None
        return await (runner or self._runner).run(
            self.fill_in(argv),
            env=self._env,
            cwd=self._cwd,
            timeout_s=CHOOSE_TIMEOUT_S,
            purpose="choose",
            deadline=deadline,
            split_stderr=True,
        )

    async def _change(
        self, purpose: Literal["start", "stop", "idle"], deadline: float | None
    ) -> None:
        service = self._definition()
        argv = {
            "start": service.start,
            "stop": service.stop,
            "idle": service.idle_command,
        }[purpose]
        if argv is None:
            # Only `start` can be missing, with `wake_on_lan` (D38): waking the
            # machine was all. The lifecycle asks for `idle` only if it's set.
            assert purpose == "start"
            return
        result = await self._runner.run(
            self.fill_in(argv),
            env=self._env,
            cwd=self._cwd,
            timeout_s=service.command_timeout_s,
            purpose=purpose,
            deadline=deadline,
        )
        if result.exit_code != 0:
            raise OperationError(
                "command_failed",
                f"{purpose} command failed",
                exit_code=result.exit_code,
                output_tail=result.output_tail,
                # It ran: a start killed by a signal (negative exit code) may
                # have launched the service before it died.
                spawned=True,
            )

    async def status(
        self,
        deadline: float | None = None,
        *,
        node: str | None = None,
        timeout_s: float | None = None,
    ) -> ObserveResult | None:
        """`node`: ask that one instead of the one in use, for `timeout_s` at
        most once the command has a slot."""
        service = self._definition()
        argv = service.status
        if argv is None:
            return None
        values = self._values()
        if node is not None:
            values = {**values, "node": node}
        started = time.monotonic()
        try:
            result = await self._runner.run(
                fill_in(argv, values),
                env=self._env,
                cwd=self._cwd,
                timeout_s=min(
                    service.command_timeout_s, timeout_s or service.command_timeout_s
                ),
                purpose="status",
                deadline=deadline,
            )
        except OperationError as exc:
            return ObserveResult(
                Observation.UNKNOWN,
                "status",
                detail=exc.kind,
                exit_code=exc.exit_code,
                latency_ms=(time.monotonic() - started) * 1000,
            )
        if result.exit_code == 0:
            state = Observation.RUNNING
        elif result.exit_code in service.stopped_exit_codes:
            state = Observation.STOPPED
        else:
            state = Observation.UNKNOWN
        return ObserveResult(
            state,
            "status",
            exit_code=result.exit_code,
            latency_ms=result.duration_ms,
        )

    def missing_executables(self) -> list[tuple[str, OperationError]]:
        service = self._definition()
        missing = []
        for purpose, argv in (
            ("choose", service.choose),
            ("start", service.start),
            ("stop", service.stop),
            ("status", service.status),
            ("idle", service.idle_command),
            ("run", service.run),
        ):
            if argv is not None and (
                error := find_missing_executable(
                    self.fill_in(argv), self._env, self._cwd
                )
            ):
                missing.append((purpose, error))
        return missing
