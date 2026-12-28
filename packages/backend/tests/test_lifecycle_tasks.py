import asyncio
from types import SimpleNamespace

from hestia.services.lifecycle_tasks import idle_monitor


class _Lifecycle:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.calls: list[float] = []
        self.rechecks: list[float] = []
        self.idle_checks = 0

    async def stop_if_idle(self, idle_timeout_s: float) -> bool:
        self.calls.append(idle_timeout_s)
        if self.fail:
            raise RuntimeError("boom")
        return False

    async def run_idle_command_if_due(self) -> bool:
        self.idle_checks += 1
        return False

    async def recheck_if_due(self, idle_timeout_s: float) -> bool:
        self.rechecks.append(idle_timeout_s)
        return False


def _instance(sid: str, *, driver: str = "command", idle=1.0, fail=False):
    service = SimpleNamespace(id=sid, has_driver=driver != "none", idle_timeout_s=idle)
    return SimpleNamespace(service=service, lifecycle=_Lifecycle(fail))


async def test_idle_monitor_keeps_going_past_a_failing_service():
    broken = _instance("broken", fail=True)
    ok = _instance("ok", idle=2.0)
    no_driver = _instance("plain", driver="none")
    never = _instance("never", idle=None)
    instances = [broken, ok, no_driver, never]

    task = asyncio.create_task(idle_monitor(lambda: instances, 0.01))
    async with asyncio.timeout(5):  # a regression fails instead of hanging
        while len(ok.lifecycle.calls) < 3:
            await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert task.cancelled()
    assert len(broken.lifecycle.calls) >= 3
    assert set(ok.lifecycle.calls) == {2.0}
    # No stop claimed: an `unknown` service may be due a fresh look instead.
    assert set(ok.lifecycle.rechecks) == {2.0}
    assert no_driver.lifecycle.calls == [] and never.lifecycle.calls == []
    # The idle command doesn't depend on an idle stop being configured.
    assert never.lifecycle.idle_checks >= 3 and no_driver.lifecycle.idle_checks == 0
