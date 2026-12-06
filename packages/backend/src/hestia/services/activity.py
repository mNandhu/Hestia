"""Activity: one service instance's in-flight count and last-activity time.

Owned and updated by `ServiceLifecycle` through leases: a request is in flight
from admission until its response is closed (finished, failed, or client gone).
Idle stop only fires when in_flight == 0, so long LLM streams are never cut off.
"""

import time
from dataclasses import dataclass, field


@dataclass
class ServiceActivity:
    in_flight: int = 0
    # Of those, proxied websockets (open until either side closes).
    open_sockets: int = 0
    last_activity: float = field(default_factory=time.monotonic)

    def idle_for(self, now: float | None = None) -> float:
        """Seconds since the last request ended; 0 while anything is in flight."""
        if self.in_flight:
            return 0.0
        return (now if now is not None else time.monotonic()) - self.last_activity
