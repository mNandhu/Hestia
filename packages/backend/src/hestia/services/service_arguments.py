"""The values its owner chose for a service's commands (D41).

A service with `arguments:` names them in its commands as `{name}`, for example
the GPU to start on. Like the node (D40), a value is chosen while the service is
down, or with a restart, and kept across restarts of Hestia. So the values in
use are those the service was started with, and `stop` or `status` can name them
too.
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from hestia.services.registry import Argument

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Choice:
    """What an owner picks for the next start: a node (None: leave it) and
    values for some of the arguments. With a `choose` command (D43), `how` it
    counts: from now on (`pin`), for one start (`once`), or not at all: the
    command decides again (`automatic`, without values)."""

    node: str | None = None
    arguments: Mapping[str, str] = field(default_factory=dict)
    how: Literal["pin", "once", "automatic"] = "pin"

    def __bool__(self) -> bool:
        return self.node is not None or bool(self.arguments) or self.how == "automatic"

    def same_values(self, other: "Choice") -> bool:
        return self.node == other.node and self.arguments == other.arguments

    def then(self, later: "Choice") -> "Choice":
        """Both, where they differ the later one."""
        if not later:
            return self
        if later.how == "automatic":
            return later
        return Choice(
            later.node or self.node,
            {**self.arguments, **later.arguments},
            later.how,
        )


class ServiceArguments:
    """The arguments of one instance and their values. Only the lifecycle
    changes them, never while the service is in use."""

    def __init__(
        self,
        service_id: str,
        definitions: Mapping[str, Argument],
        saved: Mapping[str, str] | None = None,
        chosen: Callable[[Mapping[str, str]], None] = lambda values: None,
    ):
        self.service_id = service_id
        self.definitions = definitions
        # Only what was chosen: the rest follows the definition's defaults.
        self._picked = _allowed(definitions, saved or {})
        self._chosen = chosen

    @property
    def values(self) -> dict[str, str]:
        return _values(self.definitions, self._picked)

    def problem(self, values: Mapping[str, str]) -> str | None:
        """Why `values` can't be chosen, without repeating a value."""
        for name, value in values.items():
            definition = self.definitions.get(name)
            if definition is None:
                return f"{self.service_id!r} has no argument {name!r}"
            if not definition.allows(value):
                if definition.choices:
                    return f"argument {name!r}: not one of its choices"
                return (
                    f"argument {name!r}: use letters, digits and _ . , : / @ % + = -,"
                    " starting with a letter, digit, '_', '.' or '/'"
                )
        return None

    def use(self, values: Mapping[str, str]) -> None:
        if not values:
            return
        before = self.values
        self._picked = {**self._picked, **values}
        if self.values != before:
            log.info("%s: arguments %s", self.service_id, self.values)
        self._chosen(self._picked)

    def keeps(self, definitions: Mapping[str, Argument]) -> bool:
        """Under edited definitions, those that remain have the same values."""
        now = self.values
        after = _values(definitions, _allowed(definitions, self._picked))
        return all(after[n] == now[n] for n in after if n in now)


def _allowed(
    definitions: Mapping[str, Argument], values: Mapping[str, str]
) -> dict[str, str]:
    return {
        n: v for n, v in values.items() if n in definitions and definitions[n].allows(v)
    }


def _values(
    definitions: Mapping[str, Argument], picked: Mapping[str, str]
) -> dict[str, str]:
    return {n: picked.get(n, d.initial) for n, d in definitions.items()}
