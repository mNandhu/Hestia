"""The worker threads config writes use for file I/O (D27): reading, staging
and fsyncs, kept off the event loop.

The threads are daemons, so a stuck fsync never holds up the process exiting.
A thread can't be stopped, so one stuck on a dead disk outlives the request
that started it: the pool is bounded, and once every slot is held by such a
thread, the next call waits (cancellably) for one to end instead of piling up
threads. One pool per `Runtime` (`Runtime.config_io`).
"""

import asyncio
import logging
import threading
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

# Writes are serialized (`Runtime.config_lock`) and each runs one call at a
# time: only calls abandoned by a cancelled write add to the count.
CONFIG_IO_THREADS = 4


class ConfigWorkers:
    def __init__(self, size: int = CONFIG_IO_THREADS):
        self.size = size
        self._slots = asyncio.Semaphore(size)

    async def run[T](
        self,
        fn: Callable[[], T],
        discard: Callable[[T], None] | None = None,
        unstarted: Callable[[], None] | None = None,
    ) -> T:
        """`fn()` in a thread of its own, once a slot is free. If the caller
        is cancelled meanwhile, the thread still runs its course and `discard`
        gets what it made: called by the thread itself, so it happens even if
        the event loop is gone by then. Cancelled while waiting for a slot,
        `fn` never runs: `unstarted()` is called instead (to let go of what
        `fn` would have)."""
        try:
            await self._slots.acquire()
        except BaseException:
            if unstarted is not None:
                unstarted()
            raise
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[T] = loop.create_future()
        lock = threading.Lock()
        abandoned = handed_over = False

        def drop(value: T) -> None:
            if discard is not None:
                try:
                    discard(value)
                except Exception:
                    log.exception("discarding an abandoned config write failed")

        def settle(ok: bool, value: Any) -> None:  # on the loop
            if fut.cancelled():
                if ok:
                    drop(value)
            elif ok:
                fut.set_result(value)
            else:
                fut.set_exception(value)

        def work() -> None:
            nonlocal handed_over
            try:
                try:
                    ok, value = True, fn()
                except BaseException as e:
                    ok, value = False, e
                with lock:
                    if not abandoned:
                        handed_over = True
                if not handed_over:
                    if ok:
                        drop(value)
                    return
                try:
                    loop.call_soon_threadsafe(settle, ok, value)
                except RuntimeError:  # the loop is closed
                    if ok:
                        drop(value)
            finally:
                try:
                    loop.call_soon_threadsafe(self._slots.release)
                except RuntimeError:  # the loop is closed: nobody waits
                    pass

        try:
            threading.Thread(target=work, name="hestia-config-io", daemon=True).start()
        except BaseException:
            self._slots.release()
            if unstarted is not None:
                unstarted()
            raise
        try:
            return await fut
        except asyncio.CancelledError:
            with lock:
                abandoned = not handed_over
            # Handed over: `settle` drops the result if it hasn't run yet; if
            # it has, the result is in `fut`, which the cancellation beat to us.
            if fut.done() and not fut.cancelled() and fut.exception() is None:
                drop(fut.result())
            raise
