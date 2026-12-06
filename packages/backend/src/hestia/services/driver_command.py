"""Lifecycle driver for configured start, stop and status commands."""

import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from hestia.services.command_runner import CommandRunner, find_missing_executable
from hestia.services.driver_base import Observation, ObserveResult, OperationError
from hestia.services.registry import Service


class CommandDriver:
    manages_lifecycle = True

    def __init__(
        self,
        service: Service,
        runner: CommandRunner,
        *,
        cwd: Path,
        environ: Mapping[str, str] = os.environ,
    ) -> None:
        self._service = service
        self._runner = runner
        self._cwd = cwd
        self._env = {
            "PATH": environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": environ["HOME"] if "HOME" in environ else str(Path.home()),
            "LANG": environ.get("LANG", "C.UTF-8"),
        }
        self._env.update({name: environ[name] for name in service.env})
        if service.ssh_agent and "SSH_AUTH_SOCK" in environ:
            self._env["SSH_AUTH_SOCK"] = environ["SSH_AUTH_SOCK"]

    def rebind(self, service: Service) -> None:
        """Use an edited definition with the same lifecycle key (D19): the
        argv, env and ssh_agent are unchanged, so `_env` still holds."""
        assert service.lifecycle_key() == self._service.lifecycle_key()
        self._service = service

    @property
    def env(self) -> dict[str, str]:
        return self._env.copy()

    async def start(self, deadline: float) -> None:
        # The start command shares the start budget (D21): past `deadline` it
        # is ended like a timed-out command, even if command_timeout_s is longer.
        await self._change("start", deadline)

    async def stop(self) -> None:
        await self._change("stop", None)

    async def _change(
        self, purpose: Literal["start", "stop"], deadline: float | None
    ) -> None:
        argv = self._service.start if purpose == "start" else self._service.stop
        assert argv is not None  # Required by the registry for command drivers.
        result = await self._runner.run(
            argv,
            env=self._env,
            cwd=self._cwd,
            timeout_s=self._service.command_timeout_s,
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

    async def status(self, deadline: float | None = None) -> ObserveResult | None:
        argv = self._service.status
        if argv is None:
            return None
        started = time.monotonic()
        try:
            result = await self._runner.run(
                argv,
                env=self._env,
                cwd=self._cwd,
                timeout_s=self._service.command_timeout_s,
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
        elif result.exit_code in self._service.stopped_exit_codes:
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
        missing = []
        for purpose, argv in (
            ("start", self._service.start),
            ("stop", self._service.stop),
            ("status", self._service.status),
        ):
            if argv is not None and (
                error := find_missing_executable(argv, self._env, self._cwd)
            ):
                missing.append((purpose, error))
        return missing
