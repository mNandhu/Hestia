"""Wake-on-LAN around another driver (D38): the service's machine may be
asleep. A start sends magic packets until the machine answers, then starts
the service as usual. Putting the machine to sleep is up to the service's
stop command (or request)."""

import asyncio
import logging
import socket
from collections.abc import Callable

from hestia.services.driver_base import (
    Driver,
    ObserveResult,
    OperationError,
    remaining,
)
from hestia.services.registry import Service, WakeOnLan

log = logging.getLogger(__name__)

_RESEND_S = 3.0
_CONNECT_S = 2.0
# Without `wait_for` nothing says when to stop sending.
_BURST = 3


def magic_packet(mac: str) -> bytes:
    return b"\xff" * 6 + bytes.fromhex(mac.replace(":", "").replace("-", "")) * 16


def send_magic_packet(wol: WakeOnLan) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(magic_packet(wol.mac), (wol.broadcast, wol.port))


class WakingDriver:
    manages_lifecycle = True

    def __init__(
        self,
        definition: Callable[[], Service],
        inner: Driver,
        send: Callable[[WakeOnLan], None] = send_magic_packet,
    ) -> None:
        self._definition = definition
        self._inner = inner
        self._send = send

    async def start(self, deadline: float) -> None:
        service = self._definition()
        assert service.wake_on_lan is not None
        await self._wake(service.id, service.wake_on_lan, deadline)
        await self._inner.start(deadline)

    async def _wake(self, service_id: str, wol: WakeOnLan, deadline: float) -> None:
        if wol.wait_for is None:
            for i in range(_BURST):
                if i:
                    await asyncio.sleep(min(0.2, remaining(deadline)))
                self._packet(service_id, wol)
            return
        host, _, port = wol.wait_for.rpartition(":")
        loop = asyncio.get_running_loop()
        asleep = False
        while (left := remaining(deadline)) > 0:
            tried = loop.time()
            if await _accepts(host.strip("[]"), int(port), min(_CONNECT_S, left)):
                if asleep:
                    log.info("%s: %s is up", service_id, wol.wait_for)
                return
            if not asleep:
                log.info("%s: waking %s", service_id, wol.mac)
                asleep = True
            self._packet(service_id, wol)
            pause = _RESEND_S - (loop.time() - tried)
            await asyncio.sleep(max(0.0, min(pause, remaining(deadline))))
        raise OperationError(
            "machine_unreachable",
            f"{wol.wait_for} did not answer after wake-on-LAN",
            spawned=False,
        )

    def _packet(self, service_id: str, wol: WakeOnLan) -> None:
        try:
            self._send(wol)
        except OSError as e:
            raise OperationError(
                "machine_unreachable",
                f"cannot send a wake-on-LAN packet: {e.strerror or e}",
                hint="Hestia's host must be on the machine's LAN",
                spawned=False,
            ) from e

    async def stop(self) -> None:
        await self._inner.stop()

    async def idle(self) -> None:
        await self._inner.idle()

    async def status(self, deadline: float | None = None) -> ObserveResult | None:
        return await self._inner.status(deadline)

    def exited(self) -> OperationError | None:
        return self._inner.exited()

    async def aclose(self) -> None:
        await self._inner.aclose()


async def _accepts(host: str, port: int, timeout_s: float) -> bool:
    try:
        async with asyncio.timeout(timeout_s):
            _, writer = await asyncio.open_connection(host, port)
    except OSError:  # TimeoutError too
        return False
    writer.close()
    return True
