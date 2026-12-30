"""What owners chose for their services, kept across restarts of Hestia: the
node (D40), the arguments (D41) and whether they are pinned (D43), in `hestia.state.json` next to the registry.
"""

import asyncio
import json
import logging
import os
import threading
from collections.abc import Mapping
from pathlib import Path

log = logging.getLogger(__name__)


class StateStore:
    """The choices by service id, in a JSON file. Losing it costs only the
    preferences, so a file that can't be read or written is a warning."""

    def __init__(self, path: Path):
        self._path = path
        self._nodes: dict[str, str] = {}
        self._arguments: dict[str, dict[str, str]] = {}
        # Services whose choice stands although a `choose` command could decide.
        self._pinned: frozenset[str] = frozenset()
        self._dirty = False
        self._lock = threading.Lock()

    def load(self) -> None:
        try:
            state = json.loads(self._path.read_bytes())
            nodes = {str(k): str(v) for k, v in state.get("nodes", {}).items()}
            arguments = {
                str(sid): {str(k): str(v) for k, v in values.items()}
                for sid, values in state.get("arguments", {}).items()
            }
            pinned = frozenset(str(sid) for sid in state.get("pinned", []))
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError, AttributeError) as e:
            log.warning("cannot read %s, using the defaults: %r", self._path, e)
            return
        self._nodes, self._arguments, self._pinned = nodes, arguments, pinned

    def node(self, service_id: str) -> str | None:
        return self._nodes.get(service_id)

    def arguments(self, service_id: str) -> Mapping[str, str]:
        return self._arguments.get(service_id, {})

    def set_node(self, service_id: str, node: str) -> bool:
        """True if there is something to save."""
        if self._nodes.get(service_id) == node:
            return False
        self._nodes = {**self._nodes, service_id: node}
        self._dirty = True
        return True

    def set_arguments(self, service_id: str, values: Mapping[str, str]) -> bool:
        """True if there is something to save."""
        if self._arguments.get(service_id, {}) == values:
            return False
        self._arguments = {**self._arguments, service_id: dict(values)}
        self._dirty = True
        return True

    def pinned(self, service_id: str) -> bool:
        return service_id in self._pinned

    def set_pinned(self, service_id: str, pinned: bool) -> bool:
        """True if there is something to save."""
        if pinned is self.pinned(service_id):
            return False
        self._pinned = self._pinned ^ {service_id}
        self._dirty = True
        return True

    async def save(self) -> None:
        if self._dirty:
            await asyncio.to_thread(self._write)

    def _write(self) -> None:
        # One writer at a time, each with the newest choices: a save that was
        # abandoned (shutdown) can't put older ones back.
        with self._lock:
            self._dirty = False
            state: dict[str, object] = {"nodes": self._nodes}
            if self._arguments:
                state["arguments"] = self._arguments
            if self._pinned:
                state["pinned"] = sorted(self._pinned)
            tmp = self._path.with_name(self._path.name + ".tmp")
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(state, f, indent=2)
                    f.write("\n")
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self._path)
            except OSError as e:
                self._dirty = True
                log.warning("cannot save the choices to %s: %s", self._path, e)
