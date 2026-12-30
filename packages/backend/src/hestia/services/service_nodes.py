"""Which machine a service runs on (D40).

A service with `nodes:` can run on any one of them. Its commands name the
machine as `{node}`; the node in use is a choice of its owner, made while the
service is down and kept across restarts in a small file next to the registry
(`state_store.py`). The choice is a preference, not a record of what runs: before a
start, and whenever Hestia assesses the service, the other nodes are asked too
(`NodeDriver`, `locate`), and a copy found running there is taken over.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from hestia.services.driver_base import (
    Observation,
    ObserveResult,
    OperationError,
    remaining,
)
from hestia.services.driver_command import CommandDriver

log = logging.getLogger(__name__)

# How long the other nodes get to say whether they run the service. One that
# is down or refuses the connection must not hold up a start elsewhere.
NODE_LOOK_S = 15.0


class ServiceNodes:
    """The nodes of one instance and the one in use. Only the lifecycle (an
    owner's choice) and the running operation (a copy found elsewhere) change
    it, never while the service is in use."""

    def __init__(
        self,
        service_id: str,
        nodes: list[str],
        saved: str | None = None,
        chosen: Callable[[str], None] = lambda node: None,
    ):
        self.service_id = service_id
        self.all = tuple(nodes)
        self._current = saved if saved in self.all else self.all[0]
        self._chosen = chosen

    @property
    def current(self) -> str:
        return self._current

    def use(self, node: str) -> None:
        assert node in self.all
        if node != self._current:
            log.info("%s: node %s -> %s", self.service_id, self._current, node)
            self._current = node
        self._chosen(node)


async def locate(nodes: ServiceNodes, commands: CommandDriver, deadline: float) -> bool:
    """Find the node the service runs on and use it: the one in use if it runs
    there. True if some node runs it. Never raises: a node that can't say is
    taken as not running it. Waiting for a command slot is not the node's
    silence: only `deadline` bounds that. The other nodes' answers aren't
    waited for once the one that counts is known."""
    # A silent node leaves at least half the time for the launch itself.
    look_s = min(NODE_LOOK_S, max(0.001, remaining(deadline) / 2))

    async def runs(node: str) -> bool:
        seen: ObserveResult | None = await commands.status(
            deadline, node=node, timeout_s=look_s
        )
        return seen is not None and seen.state is Observation.RUNNING

    looks = {n: asyncio.ensure_future(runs(n)) for n in nodes.all}
    try:
        if await _first_true([looks[nodes.current]]):
            return True
        others = [n for n in nodes.all if n != nodes.current]
        found = await _first_true([looks[n] for n in others])
        if found is None:
            return False
        nodes.use(next(n for n in others if looks[n] is found))
        return True
    finally:
        for look in looks.values():
            look.cancel()
        await asyncio.gather(*looks.values(), return_exceptions=True)


async def _first_true(looks: list[asyncio.Future[bool]]) -> asyncio.Future | None:
    """The first of `looks` to come out true, without waiting for the rest."""
    pending = set(looks)
    while pending:
        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        for look in looks:
            if look in done and look.result():
                return look
    return None


class NodeDriver:
    """The command driver of a service with `nodes:`: a start takes over a
    copy that already runs on any of them instead of launching a second.
    `choose` (D43) picks the node of one that has to be launched."""

    manages_lifecycle = True

    def __init__(
        self,
        nodes: ServiceNodes,
        commands: CommandDriver,
        choose: Callable[[float, bool], Awaitable[None]] | None = None,
    ):
        self._nodes = nodes
        self._commands = commands
        self._choose = choose

    async def start(self, deadline: float) -> None:
        running = await locate(self._nodes, self._commands, deadline)
        if self._choose is not None:
            await self._choose(deadline, running)
        if running:
            return
        await self._commands.start(deadline)

    async def stop(self) -> None:
        await self._commands.stop()

    async def idle(self) -> None:
        await self._commands.idle()

    async def status(self, deadline: float | None = None) -> ObserveResult | None:
        return await self._commands.status(deadline)

    def exited(self) -> OperationError | None:
        return self._commands.exited()

    async def aclose(self) -> None:
        await self._commands.aclose()
