"""Background lifecycle work the app runs: the idle monitor (D8) and boot
reconciliation (D24). Both only *claim* work on a lifecycle; the operations
themselves run as lifecycle-owned tasks.
"""

import asyncio
import logging
from collections.abc import Callable, Iterable

from hestia.services.service_instance import ServiceInstance

log = logging.getLogger(__name__)

# How long boot reconciliation waits for a service's tunnel (D30) before it
# looks: an ssh tunnel through a jump host can take seconds, and a look
# through one that isn't up yet calls a running service "up but not ready".
TUNNEL_WAIT_S = 30.0


async def idle_monitor(
    instances: Callable[[], Iterable[ServiceInstance]], interval_s: float
) -> None:
    """Every `interval_s`, claim a stop for each idle service with a driver,
    launch its idle command (D33), or claim a fresh look at one whose state is
    `unknown` (once per idle timeout).

    `stop_if_idle` only claims the stop under the lifecycle lock and returns; the
    stop runs as the lifecycle's own task. So a slow or hung stop never delays
    checks for other services, and a sequential loop is enough.
    """
    while True:
        await asyncio.sleep(interval_s)
        # Called every tick: a config edit may change the set of instances.
        for inst in list(instances()):
            timeout = inst.service.idle_timeout_s
            if not inst.service.has_driver:
                continue
            try:
                if timeout is not None and await inst.lifecycle.stop_if_idle(timeout):
                    log.info("%s: idle for %.0fs, stopping", inst.service.id, timeout)
                elif await inst.lifecycle.run_idle_command_if_due():
                    log.info("%s: idle, running its idle command", inst.service.id)
                elif timeout is not None and await inst.lifecycle.recheck_if_due(
                    timeout
                ):
                    log.info("%s: state unknown, looking again", inst.service.id)
            except Exception:
                # One broken service must not stop idle checks for the others.
                log.exception("%s: idle check failed", inst.service.id)


async def reconcile_at_boot(inst: ServiceInstance) -> None:
    """Adopt whatever state the service is in now (D24). Logs the outcome."""
    sid = inst.service.id
    try:
        service = inst.service
        # Only when a look goes through the tunnel: an HTTP readiness look,
        # or a TCP liveness look (no status command).
        if service.readiness_mode == "http" or not service.has_status:
            await inst.upstream.ready(TUNNEL_WAIT_S)
        obs = await inst.lifecycle.reconcile()
    except Exception:
        log.exception("%s: boot reconciliation failed", sid)
        return
    if obs is None:
        log.info("%s: boot reconciliation skipped (operation in progress)", sid)
        return
    detail = f" ({obs.detail})" if obs.detail else ""
    log.info(
        "%s: observed %s via %s%s at boot -> %s",
        sid,
        obs.state,
        obs.source,
        detail,
        inst.lifecycle.state,
    )
