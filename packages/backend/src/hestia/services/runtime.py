"""Runtime: everything one running Hestia process shares, hung off app.state.

No module-level singletons: tests build a fresh Runtime per app. Per-service
state lives on `ServiceInstance`s (D19), built in the app lifespan once the
shared upstream client exists, and torn down there too.
"""

import asyncio
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field

import httpx
from starlette.requests import HTTPConnection

from hestia.core.config import Settings
from hestia.services.command_runner import CommandRunner
from hestia.services.lifecycle_tasks import idle_monitor, reconcile_at_boot
from hestia.services.registry import Registry
from hestia.services.service_instance import ServiceInstance, build_instance

log = logging.getLogger(__name__)


@dataclass
class Runtime:
    settings: Settings
    registry: Registry
    # Set in the app lifespan (`open`); None / empty outside it.
    client: httpx.AsyncClient | None = None
    runner: CommandRunner | None = None
    instances: dict[str, ServiceInstance] = field(default_factory=dict)
    _tasks: list[asyncio.Task] = field(default_factory=list)

    def instance(self, service_id: str) -> ServiceInstance | None:
        return self.instances.get(service_id)

    async def open(
        self, client: httpx.AsyncClient, environ: Mapping[str, str] = os.environ
    ) -> None:
        """Build instances, then start the idle monitor and boot reconciliation
        in the background: a hung `status` (ssh) must not delay serving."""
        self.client = client
        self.runner = CommandRunner(self.settings.max_commands)
        cwd = self.settings.config_path.parent
        self.instances = {
            s.id: build_instance(s, client, self.runner, cwd=cwd, environ=environ)
            for s in self.registry.all()
        }
        for inst in self.instances.values():
            for p in inst.problems:
                log.warning("%s: %s command: %s", inst.service.id, p.purpose, p.message)
        loop = asyncio.get_running_loop()
        self._tasks.append(
            loop.create_task(
                idle_monitor(
                    lambda: self.instances.values(),
                    self.settings.idle_check_interval_s,
                ),
                name="hestia:idle-monitor",
            )
        )
        # `none` services are never reconciled: Hestia doesn't track their
        # state, and a boot probe would be traffic nobody asked for.
        for inst in self.instances.values():
            if inst.service.has_driver:
                self._tasks.append(
                    loop.create_task(
                        reconcile_at_boot(inst),
                        name=f"hestia:{inst.service.id}:reconcile",
                    )
                )

    async def aclose(self) -> None:
        """Stop background tasks, cancel lifecycle operations, release pipes.
        The client itself is closed by the lifespan's `async with`."""
        tasks, self._tasks = self._tasks, []
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Concurrently: each may wait on a command's process group being killed.
        results = await asyncio.gather(
            *(i.lifecycle.aclose() for i in self.instances.values()),
            return_exceptions=True,
        )
        for inst, r in zip(self.instances.values(), results, strict=True):
            if isinstance(r, Exception):
                log.error("%s: shutdown failed: %r", inst.service.id, r)
        if self.runner is not None:
            self.runner.close()
        self.client = None


def get_runtime(conn: HTTPConnection) -> Runtime:
    """FastAPI dependency."""
    return conn.app.state.runtime
