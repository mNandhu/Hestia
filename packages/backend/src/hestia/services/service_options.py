"""Letting a command decide where and with what a service starts (D43).

A service with `nodes:` or `arguments:` can have a `choose:` command. It prints
the combinations worth starting with, best first:

    node=compute3
    gpu=1
    reason=21.4 GB free

    node=compute2
    gpu=0

One `name=value` per line, a blank line between options; `reason` is optional
text for people. A block with only a `reason` is a note about the whole answer.
A start uses the first option, unless the owner pinned a choice or picked one
on the starting-up page. No options and exit 0 means: keep the last choice.
"""

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from hestia.services.command_runner import CommandRunner
from hestia.services.driver_base import (
    Driver,
    Observation,
    ObserveResult,
    OperationError,
)
from hestia.services.driver_command import CommandDriver
from hestia.services.service_arguments import Choice, ServiceArguments
from hestia.services.service_logs import readable
from hestia.services.service_nodes import ServiceNodes

log = logging.getLogger(__name__)

# How long the starting-up page shares an answer: reloading it doesn't run the
# command each time. The owner and a start always ask anew.
OPTIONS_SHARED_S = 10.0
REASON_MAX = 200
# How long a service gets to say whether it already runs, before a start.
_LOOK_S = 15.0


@dataclass(frozen=True)
class Option:
    """One combination the command offers."""

    choice: Choice
    # What people see, e.g. "compute3, GPU 1".
    label: str
    reason: str | None = None


@dataclass(frozen=True)
class OptionsRead:
    """One answer of the command."""

    options: tuple[Option, ...] = ()
    # About the answer as a whole, or why there is none.
    note: str | None = None
    error: OperationError | None = None
    # What the command printed, if it failed. Not for unauthenticated views (D16).
    output: str = ""
    at: float = field(default_factory=time.monotonic)

    @property
    def age_s(self) -> float:
        return time.monotonic() - self.at


class BadOptions(ValueError):
    """The command's output isn't what it should be."""


class ServiceOptions:
    """The `choose` command of one instance, and whether its answer decides
    (`automatic`) or the owner pinned a choice. Only the lifecycle and its
    running start change it."""

    def __init__(
        self,
        service_id: str,
        commands: CommandDriver,
        nodes: ServiceNodes | None,
        arguments: ServiceArguments | None,
        *,
        pinned: bool = False,
        pin_changed: Callable[[bool], None] = lambda pinned: None,
    ):
        self.service_id = service_id
        self._commands = commands
        self._nodes = nodes
        self._arguments = arguments
        self._pinned = pinned
        self._pin_changed = pin_changed
        # Picked on the starting-up page, for one start only.
        self._picked: Option | None = None
        # The current start asks the command.
        self._due = False
        self._note: str | None = None
        self._used: Option | None = None
        self.last: OptionsRead | None = None

    @property
    def automatic(self) -> bool:
        return not self._pinned

    @property
    def deciding(self) -> bool:
        """A start began and what it uses isn't settled yet."""
        return self._due

    @property
    def used(self) -> Option | None:
        """The option the last start used, if one decided it: not if it found
        a copy already running elsewhere."""
        if self._used is None or not self._in_use(self._used.choice):
            return None
        return self._used

    @property
    def reason(self) -> str | None:
        """Why the service is where it is, as the command put it."""
        if self._pinned:
            return None
        if self._used is None:
            return self._note
        return self.used.reason if self.used is not None else None

    def _in_use(self, choice: Choice) -> bool:
        values = {} if self._arguments is None else self._arguments.values
        return (
            choice.node is None
            or (self._nodes is not None and choice.node == self._nodes.current)
        ) and all(values.get(n) == v for n, v in choice.arguments.items())

    # --- the lifecycle ---

    def adopt(self, choice: Choice) -> None:
        """`choice` was just taken over: pin it, use it for one start, or let
        the command decide again."""
        if choice.how == "once" and not self._pinned:
            self._picked = self._offered(choice) or Option(choice, self.label(choice))
            return
        self._picked = None
        # Picked on the page of a pinned service: pinned to that from now on.
        pinned = choice.how != "automatic"
        if pinned:
            self._due = False  # also for a start that is asking right now
        if pinned is not self._pinned:
            self._pinned = pinned
            log.info(
                "%s: choice %s", self.service_id, "pinned" if pinned else "automatic"
            )
            self._pin_changed(pinned)

    def _offered(self, choice: Choice) -> Option | None:
        options = self.last.options if self.last is not None else ()
        return next((o for o in options if o.choice.same_values(choice)), None)

    def forget_pick(self) -> None:
        """The start a pick was made for didn't come about."""
        self._picked = None

    def begin(self) -> None:
        """A start begins."""
        self._due = not self._pinned and self._picked is None
        self._used, self._picked = self._picked, None
        self._note = None
        if not self._pinned:
            # A saved pin that an edit made impossible is over for good.
            self._pin_changed(False)

    # --- the start ---

    async def choose(self, deadline: float, running: bool = False) -> None:
        """Ask the command and use its first option, if this start should: not
        for a copy that is `running`. Raises OperationError `choose_failed`."""
        if running:
            self._due = False
        if not self._due:
            return
        read = await self.read(deadline)
        if not self._due:
            return  # pinned meanwhile
        self._due = False
        if read.error is not None:
            raise read.error
        self._note = read.note
        if not read.options:
            log.info("%s: no option offered, keeping the last choice", self.service_id)
            return
        option = read.options[0]
        log.info("%s: chose %s", self.service_id, option.label)
        if option.choice.node is not None:
            assert self._nodes is not None
            self._nodes.use(option.choice.node)
        if option.choice.arguments:
            assert self._arguments is not None
            self._arguments.use(option.choice.arguments)
        self._used = option

    # --- the command ---

    async def read(
        self, deadline: float | None = None, runner: CommandRunner | None = None
    ) -> OptionsRead:
        """Run the command. Its failure is a result, not an exception."""
        try:
            result = await self._commands.choose(deadline, runner)
        except OperationError as e:
            message = (
                "the choose command did not finish in time"
                if e.kind == "command_timeout"
                else f"choose command: {e}"
            )
            self.last = _failed(message, e.output_tail or "", hint=e.hint)
            return self.last
        output = result.output_tail + result.stderr_tail
        if result.exit_code != 0:
            self.last = _failed(
                "choose command failed",
                output,
                exit_code=result.exit_code,
                reason=_first_reason(result.output_tail),
            )
            return self.last
        try:
            if result.truncated:
                raise BadOptions("too much of it")
            options, note = self.parse(result.output_tail)
        except BadOptions as e:
            # Where it went wrong can name something the command printed (D16).
            self.last = _failed(
                "choose command printed something unusable",
                output,
                detail=f"The output of the choose command is unusable: {e}",
            )
            return self.last
        self.last = OptionsRead(options, note)
        return self.last

    def label(self, choice: Choice) -> str:
        definitions = {} if self._arguments is None else self._arguments.definitions
        parts = [] if choice.node is None else [choice.node]
        for name, value in choice.arguments.items():
            parts.append(f"{definitions[name].label or name} {value}")
        return ", ".join(parts)

    def parse(self, output: str) -> tuple[tuple[Option, ...], str | None]:
        """The options in `output` and the note about them. Raises BadOptions."""
        options: list[Option] = []
        note: str | None = None
        for first, block in _blocks(output):
            reason = _reason(block.pop("reason", ""))
            if not block:
                note = reason or note
                continue
            node = block.pop("node", None)
            if node is not None and (
                self._nodes is None or node not in self._nodes.all
            ):
                raise BadOptions(f"line {first}: not one of the service's nodes")
            if block:
                problem = (
                    "the service has no arguments"
                    if self._arguments is None
                    else self._arguments.problem(block)
                )
                if problem is not None:
                    raise BadOptions(f"line {first}: {problem}")
            choice = Choice(node, block)
            if not any(o.choice.same_values(choice) for o in options):
                options.append(Option(choice, self.label(choice), reason))
        return tuple(options), note


def _blocks(output: str) -> list[tuple[int, dict[str, str]]]:
    """The first line's number and the values of each block of lines."""
    blocks: list[tuple[int, dict[str, str]]] = []
    fresh = True
    for number, line in enumerate(output.splitlines(), 1):
        if not line.strip():
            fresh = True
            continue
        name, equals, value = line.partition("=")
        name = name.strip()
        if not equals or not name.isidentifier():
            raise BadOptions(f"line {number}: not name=value")
        if fresh:
            blocks.append((number, {}))
            fresh = False
        block = blocks[-1][1]
        if name in block:
            raise BadOptions(
                f"line {number}: a name given twice (options need a blank line"
                " between them)"
            )
        block[name] = value.strip()
    return blocks


def _first_reason(output: str) -> str | None:
    """Why a failed command says it failed, whatever else it printed."""
    for line in output.splitlines():
        name, equals, value = line.partition("=")
        if equals and name.strip() == "reason":
            return _reason(value)
    return None


def _reason(text: str) -> str | None:
    text = readable(text, False).strip()
    if len(text) > REASON_MAX:
        text = text[: REASON_MAX - 1].rstrip() + "…"
    return text or None


def _failed(
    message: str,
    output: str,
    *,
    exit_code: int | None = None,
    reason: str | None = None,
    detail: str | None = None,
    hint: str | None = None,
) -> OptionsRead:
    """`reason` is the command's own; `detail` is Hestia's, for the owner."""
    error = OperationError(
        "choose_failed",
        message,
        exit_code=exit_code,
        output_tail=output,
        hint=hint,
        reason=reason or detail,
        # The start command never ran: nothing to look for.
        spawned=False,
    )
    return OptionsRead(note=reason, error=error, output=readable(output, False))


class ChoosingDriver:
    """Around the driver of a service with `choose:` and no `nodes:` (with
    them, `NodeDriver` does this): the command decides before a start, unless
    the service already runs, with the values it was started with."""

    manages_lifecycle = True

    def __init__(self, options: ServiceOptions, inner: Driver):
        self._options = options
        self._inner = inner

    async def start(self, deadline: float) -> None:
        look_until = min(deadline, time.monotonic() + _LOOK_S)
        seen = await self._inner.status(look_until)
        running = seen is not None and seen.state is Observation.RUNNING
        await self._options.choose(deadline, running)
        await self._inner.start(deadline)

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


class SharedReads:
    """Looks at the options for people: one at a time per service, its answer
    for everyone who asked meanwhile. `spawn` owns the task, so whoever asked may
    go away."""

    def __init__(self, spawn: Callable[..., asyncio.Task]):
        self._spawn = spawn
        self._running: dict[ServiceOptions, asyncio.Task[OptionsRead]] = {}

    def running(self, options: ServiceOptions) -> bool:
        return options in self._running

    def begin(
        self, options: ServiceOptions, runner: CommandRunner, timeout_s: float
    ) -> asyncio.Task[OptionsRead]:
        task = self._running.get(options)
        if task is None:
            task = self._spawn(
                options.read(time.monotonic() + timeout_s, runner),
                name=f"hestia:{options.service_id}:options",
            )
            self._running[options] = task
            task.add_done_callback(lambda _: self._running.pop(options, None))
        return task
