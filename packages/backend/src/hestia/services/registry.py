"""Service registry: the declarative list of Services, loaded from YAML.

The YAML never holds secrets: `env:` lists the *names* of variables passed to
commands, whose values come from Hestia's own environment (D12).
"""

import hashlib
import ipaddress
import os
import re
import ssl
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit, urlunsplit

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)
from pydantic_core import to_jsonable_python

SERVICE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_UPSTREAM_USERINFO = re.compile(r"https?:[/\\]*[^/\\?#]*@", re.IGNORECASE)
CONTAINER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
# A node's name goes into commands (D40): never an option or a shell word.
NODE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
NODE_PLACEHOLDER = "{node}"
# `{name}` in commands for each of a service's `arguments` (D41).
ARGUMENT_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
# What may be typed for an argument without `choices`. A command may hand it to
# a shell (`ssh box "run.sh {gpu}"`): never an option, a space or a character a
# shell would act on.
ARGUMENT_VALUE = re.compile(r"^[A-Za-z0-9_./][A-Za-z0-9_.,:/@%+=-]{0,254}$")
_PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]*)\}")
MAC_ADDRESS = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")
# `${NAME}` in a request's url, headers or body (D37).
ENV_PLACEHOLDER = re.compile(r"\$\{([^}]*)\}")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

DriverKind = Literal["none", "command", "docker", "process", "http"]
ReadinessMode = Literal["http", "tcp", "command", "none"]
Argv = list[str]

# Fields that only mean something when Hestia starts/stops the service. Setting
# any of them on a `driver: none` service is a config error (likely a typo'd driver).
DRIVER_OPTIONS = frozenset(
    {
        "start",
        "stop",
        "status",
        "command_timeout_s",
        "env",
        "ssh_agent",
        "stopped_exit_codes",
        "idle_timeout_s",
        "idle_command",
        "idle_command_after_s",
        "start_timeout_s",
        "stop_confirm_s",
        "max_waiting",
        "wake_page",
        "container",
        "docker_host",
        "run",
        "start_request",
        "stop_request",
        "wake_on_lan",
        "nodes",
        "ask_node",
        "arguments",
        "choose",
    }
)

# Of those, the ones only some drivers use.
ONLY_WITH_DRIVER: dict[str, tuple[DriverKind, ...]] = {
    "start": ("command",),
    "stop": ("command",),
    # docker and process know the state themselves.
    "status": ("command", "http"),
    "stopped_exit_codes": ("command", "http"),
    "container": ("docker",),
    "docker_host": ("docker",),
    "run": ("process",),
    "start_request": ("http",),
    "stop_request": ("http",),
    # A process runs on Hestia's own machine.
    "wake_on_lan": ("command", "docker", "http"),
    "nodes": ("command",),
    "ask_node": ("command",),
    # Those that start it with a command line.
    "arguments": ("command", "process"),
    "choose": ("command", "process"),
}

# Of those, the ones a `tunnel` or `logs` command on a `driver: none` service
# uses too.
COMMAND_OPTIONS = frozenset({"env", "ssh_agent"})


# Edit tiers (D27): how dangerous changing a field through the API is.
# `HESTIA_CONFIG_EDITS=<tier>` allows that tier and every tier before it here.
EditTier = Literal["tuning", "routing", "exec"]
EditLevel = Literal["off", "tuning", "routing", "exec"]
TIER_ORDER: tuple[EditTier, ...] = ("tuning", "routing", "exec")

# Every Service field must be listed (a test enforces it). Adding or removing a
# whole service is `routing`. `id` is the key, never edited in place.
FIELD_TIERS: dict[str, EditTier] = {
    # Timing and limits: harmless.
    "timeouts": "tuning",
    "health_ok_status": "tuning",
    "stopped_exit_codes": "tuning",
    "command_timeout_s": "tuning",
    "idle_timeout_s": "tuning",
    "idle_command_after_s": "tuning",
    "start_timeout_s": "tuning",
    "stop_confirm_s": "tuning",
    "max_waiting": "tuning",
    "wake_page": "tuning",
    "ask_node": "tuning",
    # Read at each probe. (Null <-> a path also flips the default readiness
    # mode, a lifecycle change: D19's busy check still applies.)
    "health_path": "tuning",
    # Where traffic goes and how readiness is decided.
    "upstream": "routing",
    "readiness": "routing",
    # Which certificate the upstream must present, and whether a same-origin
    # `Origin` is rewritten to the upstream's (both change who can reach it).
    "tls_ca": "routing",
    "rewrite_origin": "routing",
    # Opens a listener on Hestia's host (D32).
    "port": "routing",
    # Runs code on other hosts.
    "driver": "exec",
    "start": "exec",
    "stop": "exec",
    "status": "exec",
    "idle_command": "exec",
    "env": "exec",
    "ssh_agent": "exec",
    "tunnel": "exec",
    "logs": "exec",
    "run": "exec",
    # Hestia's own credentials and network position reach these.
    "container": "exec",
    "docker_host": "exec",
    "start_request": "exec",
    "stop_request": "exec",
    "wake_on_lan": "exec",
    "nodes": "exec",
    "arguments": "exec",
    "choose": "exec",
}


def tier_allowed(tier: EditTier, level: EditLevel) -> bool:
    return level != "off" and TIER_ORDER.index(tier) <= TIER_ORDER.index(level)


def config_revision(raw: bytes) -> str:
    """Revision of the config file's exact bytes (D27 `ETag`)."""
    return hashlib.sha256(raw).hexdigest()[:16]


@dataclass(frozen=True)
class ConfigIssue:
    """One problem in a service definition, for the dashboard to place on a field.

    `loc` is relative to the service body (`["timeouts", "read_s"]`, list indices
    stringified); `[]` means the service as a whole. `msg` is the message alone,
    the same text `str(RegistryError)` shows after `loc`.
    """

    loc: tuple[str, ...]
    msg: str

    def wire(self) -> dict[str, object]:
        return {"loc": list(self.loc), "msg": self.msg}


class RegistryError(Exception):
    """Registry file missing or invalid. Message is safe to show to the user.

    `issues` is set when the problem is one service's definition; the message
    stays the single human-readable string (the CLI and logs show it)."""

    def __init__(self, message: str, issues: Sequence[ConfigIssue] = ()):
        super().__init__(message)
        self.issues = tuple(issues)


class Timeouts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Time to open a TCP connection to the upstream.
    connect_s: float = Field(default=10.0, gt=0)
    # Max gap between bytes from the upstream. Generous: a cold model load can
    # stall the first token for minutes. None disables it.
    read_s: float | None = Field(default=600.0, gt=0)


def _argv(v: Argv | None) -> Argv | None:
    if v is not None and (not v or not all(isinstance(a, str) and a for a in v)):
        raise ValueError("must be a non-empty list of non-empty strings")
    return v


class HttpCall(BaseModel):
    """A request that starts or stops a service (D37). `${NAME}` in the url,
    a header value or the body is replaced by that variable of Hestia's
    environment, which the service must list in `env`: secrets never go into
    the file."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    url: str
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "POST"
    headers: dict[str, str] = Field(default_factory=dict)
    body: str | None = None
    # As the service's `tls_ca`, for this request.
    tls_ca: str | None = None

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        # Never echo it: it can hold a webhook's secret.
        parts = urlsplit(ENV_PLACEHOLDER.sub("x", v))
        try:
            ok = (
                parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
            )
        except ValueError:
            ok = False
        if not ok or _CONTROL_CHARS.search(v) or " " in v:
            raise ValueError("must be an http or https URL")
        if "@" in parts.netloc:
            raise ValueError("must not include credentials (URL userinfo)")
        return v

    @field_validator("tls_ca")
    @classmethod
    def _tls_ca(cls, v: str | None) -> str | None:
        return _pem(v)

    def env_names(self) -> set[str]:
        texts = [self.url, *self.headers.values(), self.body or ""]
        return {n for text in texts for n in ENV_PLACEHOLDER.findall(text)}


class WakeOnLan(BaseModel):
    """Wake the machine a service runs on before starting it (D38)."""

    model_config = ConfigDict(extra="forbid")

    mac: str
    # Where the magic packet goes: the broadcast address of the machine's LAN.
    # Hestia's host must be on that LAN.
    broadcast: str = "255.255.255.255"
    port: int = Field(default=9, ge=1, le=65535)
    # `host:port` that accepts connections once the machine is up, e.g. its
    # ssh port. The start command or request waits for it.
    wait_for: str | None = None

    @field_validator("mac")
    @classmethod
    def _mac(cls, v: str) -> str:
        if not MAC_ADDRESS.fullmatch(v):
            raise ValueError("must be a MAC address such as 00:11:22:33:44:55")
        return v

    @field_validator("broadcast")
    @classmethod
    def _broadcast(cls, v: str) -> str:
        try:
            return str(ipaddress.IPv4Address(v))
        except ValueError:
            raise ValueError("must be an IPv4 address") from None

    @field_validator("wait_for")
    @classmethod
    def _wait_for(cls, v: str | None) -> str | None:
        if v is not None:
            host, _, port = v.rpartition(":")
            if not host or not port.isdecimal() or not 1 <= int(port) <= 65535:
                raise ValueError("must be host:port")
        return v


class Argument(BaseModel):
    """A value the owner chooses for the service's commands (D41): `{name}` in
    them is replaced by the one chosen last, else the default."""

    # A bare number in the file (`choices: [0, 1]`) means its text.
    model_config = ConfigDict(
        extra="forbid", hide_input_in_errors=True, coerce_numbers_to_str=True
    )

    # What the dashboard calls it; its name if left out.
    label: str | None = Field(default=None, min_length=1, max_length=40)
    # Left out: the first of `choices`.
    default: str | None = None
    # The values to choose from. Empty: anything ARGUMENT_VALUE accepts.
    choices: list[str] = Field(default_factory=list)
    # The starting-up page asks for it too, as `ask_node` does for the node.
    ask: bool = False

    @field_validator("label", "default")
    @classmethod
    def _text(cls, v: str | None) -> str | None:
        if v is not None and _CONTROL_CHARS.search(v):
            raise ValueError("must not contain control characters")
        return v

    @model_validator(mode="after")
    def _values(self) -> Self:
        values = [*self.choices, *([] if self.default is None else [self.default])]
        if not values:
            raise ValueError("needs choices or a default")
        if any(not v or len(v) > 255 or _CONTROL_CHARS.search(v) for v in values):
            raise ValueError(
                "values must be 1 to 255 characters, without control characters"
            )
        if len(set(self.choices)) != len(self.choices):
            raise ValueError("choices must not list a value twice")
        if self.choices and self.default not in (None, *self.choices):
            raise ValueError("default must be one of the choices")
        if self.ask and not self.choices:
            # That page is open to anyone who can reach the service.
            raise ValueError("ask needs choices")
        return self

    @property
    def initial(self) -> str:
        return self.choices[0] if self.default is None else self.default

    def allows(self, value: str) -> bool:
        if self.choices:
            return value in self.choices
        return value == self.default or bool(ARGUMENT_VALUE.fullmatch(value))


class Service(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    id: str
    # Base URL requests are forwarded to; the path after /services/<id> is appended.
    upstream: HttpUrl
    # Path on the upstream that answers when the service is ready. null disables
    # HTTP probing (readiness then defaults to `tcp`, D14/D22).
    health_path: str | None = "/"
    # Status codes counting as healthy. None = any 2xx (D18).
    health_ok_status: list[int] | None = None
    # How a starting service is judged ready (D22). None = `http` if health_path
    # is set, else `tcp`. Resolved by `readiness_mode`.
    readiness: ReadinessMode | None = None
    timeouts: Timeouts = Timeouts()
    # A command Hestia keeps running while the service is configured, e.g.
    # `[ssh, -N, -L, 127.0.0.1:17670:127.0.0.1:7670, gpu-box]` (D30). The
    # upstream then names its local end, which must be a loopback address.
    # Restarted when it exits; uses `env` and `ssh_agent` like commands.
    tunnel: Argv | None = None
    # Prints the service's recent log lines and exits, e.g.
    # `[ssh, box, journalctl, -u, app, -n, "500"]`; run when the dashboard shows
    # them (D39). Works with any driver and never wakes the service. Uses `env`
    # and `ssh_agent` like commands.
    logs: Argv | None = None
    # PEM certificate(s) the upstream's TLS chain must end in, instead of the
    # system CAs: a self-signed upstream. Only with an https upstream.
    tls_ca: str | None = None
    # Rewrite a request's `Origin` to the upstream's origin when it is
    # Hestia's own (same-origin), for apps that compare `Origin` with `Host`.
    # A cross-site `Origin` still goes through unchanged.
    rewrite_origin: bool = False
    # Also serve this service at the root of its own listener, on Hestia's
    # proxy host (D32): for apps that use root-absolute paths, which break
    # under `/services/<id>/`. That path keeps working.
    port: int | None = Field(default=None, ge=1, le=65535, strict=True)

    # --- lifecycle (D7, D10–D13, D20–D22) ---
    driver: DriverKind = "none"
    # argv lists, run without a shell. start must return once launched, and
    # within start_timeout_s: past it, it is ended like a timed-out command.
    start: Argv | None = None
    stop: Argv | None = None
    # Optional: exit 0 = running, exit in stopped_exit_codes = stopped, else unknown.
    status: Argv | None = None
    stopped_exit_codes: list[int] = Field(default_factory=lambda: [3])
    # Per command run (a start also ends at start_timeout_s); then SIGTERM
    # the process group, 5 s grace, SIGKILL.
    command_timeout_s: float = Field(default=60.0, gt=0)
    # `driver: docker` (D36): the container's name or id, and the Docker Engine
    # that has it (`unix://<socket>` or `tcp://<host>:<port>`).
    container: str | None = None
    docker_host: str = "unix:///var/run/docker.sock"
    # `driver: process` (D36): a command that stays in the foreground, run as
    # Hestia's own child and ended with SIGTERM (then SIGKILL).
    run: Argv | None = None
    # `driver: http` (D37): the requests that start and stop it.
    start_request: HttpCall | None = None
    stop_request: HttpCall | None = None
    # Wake the service's machine first (D38). With `driver: command`, `start`
    # may then be left out: what the machine starts by itself is enough.
    wake_on_lan: WakeOnLan | None = None
    # Machines the service can run on, one at a time (D40). `{node}` in its
    # commands (start, stop, status, idle_command, logs) is the one in use: the
    # first, until another is chosen while the service is down.
    nodes: list[str] = Field(default_factory=list)
    # A browser opening a page while it sleeps is asked which node to use.
    # Other requests start it on the node last used.
    ask_node: bool = False
    # Values chosen before a start, by name (D41), e.g. which GPU to use:
    # `{gpu}` in the commands is the one chosen last, else its default.
    arguments: dict[str, Argument] = Field(default_factory=dict)
    # Decides both before a start (D43): prints `node=...`, `<argument>=...` and
    # optionally `reason=...` lines, a blank line between options, best first.
    # The first is used, unless its owner pinned a choice; `ask_node` or an
    # argument's `ask` makes the starting-up page offer them all instead.
    choose: Argv | None = None
    # Names of env vars passed through to commands (values from Hestia's env).
    env: list[str] = Field(default_factory=list)
    # Pass SSH_AUTH_SOCK to commands (D16).
    ssh_agent: bool = False
    # Stop once idle for this long. None = never idle-stop.
    idle_timeout_s: float | None = Field(default=900.0, gt=0)
    # Run once per idle period, after this long idle, while the service stays
    # up: a lighter step before the idle stop, e.g. freeing GPU memory (D33).
    idle_command: Argv | None = None
    idle_command_after_s: float | None = Field(default=None, gt=0)
    # Max time from a request's arrival until the service is ready (D21).
    start_timeout_s: float = Field(default=120.0, gt=0)
    # After stop exits 0, how long to wait for an observation of `stopped` (D11).
    stop_confirm_s: float = Field(default=15.0, gt=0)
    # Max requests waiting for this service to become ready → else 503 queue_full.
    max_waiting: int = Field(default=100, ge=1)
    # A browser opening a page while it sleeps gets the "starting up" page
    # (which wakes it) instead of a load that hangs until it's ready (D31).
    wake_page: bool = True

    @field_validator("upstream", mode="wrap")
    @classmethod
    def _base_url(cls, value: object, handler: ValidatorFunctionWrapHandler) -> HttpUrl:
        url = handler(value)
        # HttpUrl normalizes an empty userinfo marker away.
        if (
            url.username is not None
            or url.password is not None
            or (isinstance(value, str) and _UPSTREAM_USERINFO.match(value.strip()))
        ):
            raise ValueError("must not include credentials (URL userinfo)")
        if url.query is not None or url.fragment is not None:
            raise ValueError("must not include a query or fragment")
        return url

    @field_validator("health_path")
    @classmethod
    def _health_path(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if _CONTROL_CHARS.search(v):
            # httpx rejects the URL, and every readiness poll would fail.
            raise ValueError("must not contain control characters")
        return v if v.startswith("/") else "/" + v

    @field_validator(
        "start", "stop", "status", "idle_command", "tunnel", "logs", "run", "choose"
    )
    @classmethod
    def _nonempty_argv(cls, v: Argv | None) -> Argv | None:
        return _argv(v)

    @field_validator("tls_ca")
    @classmethod
    def _tls_ca(cls, v: str | None) -> str | None:
        return _pem(v)

    @field_validator("container")
    @classmethod
    def _container(cls, v: str | None) -> str | None:
        if v is not None and not CONTAINER_NAME.fullmatch(v):
            raise ValueError("must be a container name or id")
        return v

    @field_validator("docker_host")
    @classmethod
    def _docker_host(cls, v: str) -> str:
        parts = urlsplit(v)
        try:
            ok = (
                parts.path.startswith("/") and not parts.netloc
                if parts.scheme == "unix"
                else parts.scheme == "tcp"
                and parts.hostname
                and parts.port
                and parts.path in ("", "/")
            )
        except ValueError:
            ok = False
        if not ok or "@" in v:
            raise ValueError("must be unix:///path/to/socket or tcp://host:port")
        return v

    @field_validator("nodes")
    @classmethod
    def _node_names(cls, v: list[str]) -> list[str]:
        if not all(NODE_NAME.fullmatch(n) for n in v):
            raise ValueError("must be names of letters, digits, '.', '_' and '-'")
        if len(set(v)) != len(v):
            raise ValueError("must not name a node twice")
        return v

    @field_validator("arguments")
    @classmethod
    def _argument_names(cls, v: dict[str, Argument]) -> dict[str, Argument]:
        if not all(ARGUMENT_NAME.fullmatch(n) and n != "node" for n in v):
            raise ValueError(
                "names must be lowercase letters, digits and '_' (and not 'node')"
            )
        return v

    @field_validator("health_ok_status")
    @classmethod
    def _status_codes(cls, v: list[int] | None) -> list[int] | None:
        if v is not None and (not v or any(not 100 <= c <= 599 for c in v)):
            raise ValueError("must be a non-empty list of HTTP status codes")
        return v

    @field_validator("env")
    @classmethod
    def _env_names(cls, v: list[str]) -> list[str]:
        for i, name in enumerate(v):
            if not ENV_NAME.fullmatch(name):
                # Never echo the item: it may be a value (`NAME=value`, a
                # pasted token) and this message reaches API responses.
                raise ValueError(
                    f"env item {i} is not a variable name (list names only;"
                    " values come from Hestia's environment)"
                )
            if name.upper().startswith("HESTIA_"):
                raise ValueError(f"{name!r}: Hestia's own settings are never passed")
            if name == "SSH_AUTH_SOCK":
                raise ValueError("use `ssh_agent: true` instead of env SSH_AUTH_SOCK")
        return v

    @model_validator(mode="after")
    def _driver_options(self) -> Self:
        if self.driver == "none":
            # These are commands too: they may use env and ssh_agent.
            runs = self.tunnel is not None or self.logs is not None
            allowed = COMMAND_OPTIONS if runs else frozenset()
            stray = sorted((DRIVER_OPTIONS - allowed) & self.model_fields_set)
            if stray:
                raise ValueError(
                    f"{', '.join(stray)} only apply with a driver (driver is 'none')"
                )
        else:
            for name, drivers in ONLY_WITH_DRIVER.items():
                default = (
                    type(self).model_fields[name].get_default(call_default_factory=True)
                )
                if self.driver not in drivers and getattr(self, name) != default:
                    raise ValueError(
                        f"{name} only applies with driver {' or '.join(map(repr, drivers))}"
                    )
            needed: dict[str, tuple[str, ...]] = {
                "command": ("start", "stop"),
                "docker": ("container",),
                "process": ("run",),
                "http": ("start_request", "stop_request"),
            }
            missing = [f for f in needed[self.driver] if getattr(self, f) is None]
            if self.wake_on_lan is not None and "start" in missing:
                missing.remove("start")
            if missing:
                raise ValueError(
                    f"driver {self.driver!r} needs {' and '.join(missing)}"
                )
            self._requests_and_waking()
        self._node_options()
        self._argument_options()
        self._choose_options()
        if (self.idle_command is None) != (self.idle_command_after_s is None):
            raise ValueError("idle_command and idle_command_after_s go together")
        if (
            self.idle_command_after_s is not None
            and self.idle_timeout_s is not None
            and self.idle_command_after_s >= self.idle_timeout_s
        ):
            raise ValueError("idle_command_after_s must be less than idle_timeout_s")
        mode = self.readiness_mode
        if mode == "http" and self.health_path is None:
            raise ValueError("readiness 'http' needs a health_path")
        if mode == "command" and self.status is None:
            raise ValueError("readiness 'command' needs a status command")
        if self.health_ok_status is not None and self.health_path is None:
            raise ValueError("health_ok_status needs a health_path")
        if self.tls_ca is not None and self.upstream.scheme != "https":
            raise ValueError("tls_ca needs an https upstream")
        if self.tunnel is not None:
            if not _is_loopback(self.upstream.host):
                raise ValueError(
                    "with a tunnel, upstream must name its local end"
                    " (localhost or a loopback address)"
                )
            if self.has_driver and mode == "tcp":
                # The tunnel's local port accepts even when the far end is down.
                raise ValueError(
                    "readiness 'tcp' can't see through a tunnel: set a"
                    " health_path or use readiness 'command'"
                )
        return self

    def _node_options(self) -> None:
        if not self.nodes:
            if self.ask_node:
                raise ValueError("ask_node needs nodes")
            return
        for name in ("start", "stop", "status"):
            # Without them Hestia couldn't tell which node runs it.
            argv: Argv | None = getattr(self, name)
            if argv is None or not any(NODE_PLACEHOLDER in a for a in argv):
                raise ValueError(f"with nodes, {name} must contain {NODE_PLACEHOLDER}")
        if self.wake_on_lan is not None:
            raise ValueError("wake_on_lan names one machine: it can't go with nodes")
        if not self.wake_page and self.ask_node:
            raise ValueError("ask_node needs wake_page: that page asks")

    def _argument_options(self) -> None:
        launch = [*(self.start or []), *(self.run or [])]
        for name, argument in self.arguments.items():
            if not any(f"{{{name}}}" in a for a in launch):
                command = "run" if self.driver == "process" else "start"
                raise ValueError(
                    f"argument {name!r}: {command} must contain {{{name}}}"
                )
            if argument.ask and not self.wake_page:
                raise ValueError(
                    f"argument {name!r}: ask needs wake_page: that page asks"
                )

    def _choose_options(self) -> None:
        if self.choose is None:
            return
        if not self.nodes and not self.arguments:
            raise ValueError("choose needs nodes or arguments to choose")
        if "reason" in self.arguments:
            raise ValueError(
                "with choose, no argument can be named 'reason': its output uses it"
            )
        if self.driver == "command" and self.status is None:
            # Choosing for one that already runs would lose what it runs with.
            raise ValueError("choose needs a status command")

    def _requests_and_waking(self) -> None:
        for name in ("start_request", "stop_request"):
            call: HttpCall | None = getattr(self, name)
            unlisted = sorted(call.env_names() - set(self.env)) if call else []
            if unlisted:
                raise ValueError(
                    f"{name} uses ${{...}} names that are not listed in env"
                )
        wol = self.wake_on_lan
        starts = self.driver != "command" or self.start is not None
        if wol is not None and wol.wait_for is None and starts:
            raise ValueError(
                "wake_on_lan needs wait_for (host:port, e.g. the machine's ssh"
                " port): the start has to wait until the machine is up"
            )

    @property
    def readiness_mode(self) -> ReadinessMode:
        if self.readiness is not None:
            return self.readiness
        return "http" if self.health_path is not None else "tcp"

    @property
    def has_driver(self) -> bool:
        """True if Hestia can start/stop this service (wake + idle stop)."""
        return self.driver != "none"

    @property
    def has_status(self) -> bool:
        """Its driver can say whether it's running: from a `status` command,
        or because Docker or Hestia itself knows."""
        return self.status is not None or self.driver in ("docker", "process")

    def lifecycle_key(self) -> tuple:
        """Fields whose change makes a running instance stale (D19): a change
        needs a new instance, so it's refused (409) while the service is busy.
        Every other field is applied to the live instance (`rebind`). All of
        these are `routing` or `exec` tier (a test enforces it)."""
        return (
            self.upstream_base,
            self.driver,
            self.start,
            self.stop,
            self.status,
            self.idle_command,
            tuple(self.env),
            self.ssh_agent,
            self.readiness_mode,
            None if self.tunnel is None else tuple(self.tunnel),
            self.tls_ca,
            self.container,
            self.docker_host,
            self.run,
            self.start_request,
            self.stop_request,
            self.wake_on_lan,
            tuple(self.nodes),
            self.arguments,
            self.choose,
        )

    def changed_fields(self, other: "Service") -> list[str]:
        """Names of fields that differ from `other` (same id assumed)."""
        return [f for f in FIELD_TIERS if getattr(self, f) != getattr(other, f)]

    @property
    def upstream_base(self) -> str:
        parts = urlsplit(str(self.upstream))
        # Keep legacy definitions that bypass validation safe to route and display.
        host = parts.netloc.rsplit("@", 1)[-1]
        return urlunsplit((parts.scheme, host, parts.path.rstrip("/"), "", ""))


def upstream_ssl(pem: str) -> ssl.SSLContext:
    """A client TLS context trusting only the certificates in `pem`. Strict
    X.509 checks are off: the pinned certificate is often a self-signed one
    without the extensions a public CA would add. A pinned leaf (not a CA)
    is enough. The hostname is still checked: the certificate must name the
    upstream's host (`localhost` through a tunnel)."""
    ctx = ssl.create_default_context(cadata=pem)
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    ctx.verify_flags |= getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
    return ctx


def _pem(v: str | None) -> str | None:
    if v is not None:
        # Never echo it: the message reaches API responses.
        try:
            upstream_ssl(v)
        except (ssl.SSLError, ValueError) as e:
            raise ValueError(
                "must be one or more PEM certificates (-----BEGIN CERTIFICATE-----)"
            ) from e
    return v


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def fill_in(argv: Argv, values: Mapping[str, str]) -> Argv:
    """The command with `{name}` replaced for each of `values`: the node in use
    (D40) and the arguments (D41). Other braces stay as written, and so does
    whatever a value itself contains."""
    return [_PLACEHOLDER.sub(lambda m: values.get(m[1], m[0]), a) for a in argv]


def field_defaults() -> dict[str, object]:
    """What each optional field is when the YAML leaves it out, as JSON values.
    Required fields have none."""
    return {
        name: to_jsonable_python(info.get_default(call_default_factory=True))
        for name, info in Service.model_fields.items()
        if not info.is_required()
    }


class Registry:
    def __init__(self, services: list[Service], revision: str | None = None):
        self._by_id = {s.id: s for s in services}
        # Revision of the file this was loaded from (D27); None if not from a file.
        self.revision = revision

    def get(self, service_id: str) -> Service | None:
        return self._by_id.get(service_id)

    def all(self) -> list[Service]:
        return list(self._by_id.values())

    @classmethod
    def from_dict(
        cls, data: Mapping | None, environ: Mapping[str, str] | None = None
    ) -> "Registry":
        """`environ`: where `env:` names must exist; defaults to os.environ (D20)."""
        environ = os.environ if environ is None else environ
        if data is not None and not isinstance(data, Mapping):
            raise RegistryError("top level must be a mapping")
        raw = data.get("services") if data is not None else None
        if raw is None or raw == []:
            return cls([])
        if not isinstance(raw, Mapping):
            raise RegistryError("`services` must be a mapping of id -> service")
        services = []
        for sid, body in raw.items():
            if not isinstance(sid, str) or not SERVICE_ID.fullmatch(sid):
                message = (
                    f"invalid service id {sid!r}: use lowercase letters, digits, '-'"
                )
                raise RegistryError(message, [ConfigIssue((), message)])
            if not isinstance(body, Mapping):
                raise RegistryError(
                    f"service {sid!r}: must be a mapping of fields",
                    [ConfigIssue((), "must be a mapping of fields")],
                )
            try:
                service = Service.model_validate({**body, "id": sid})
            except ValidationError as e:
                raise RegistryError(f"service {sid!r}: {_errors(e)}", _issues(e)) from e
            unset = [n for n in service.env if n not in environ]
            if unset:
                msg = "env names not set in Hestia's environment: " + ", ".join(unset)
                raise RegistryError(
                    f"service {sid!r}: {msg}", [ConfigIssue(("env",), msg)]
                )
            services.append(service)
        for sid, msg in port_issues(services).items():
            raise RegistryError(
                f"service {sid!r}: port: {msg}", [ConfigIssue(("port",), msg)]
            )
        return cls(services)

    @classmethod
    def load(cls, path: Path, environ: Mapping[str, str] | None = None) -> "Registry":
        if not path.exists():
            raise RegistryError(f"registry file not found: {path}")
        raw = path.read_bytes()
        try:
            data = yaml.safe_load(raw)
        except yaml.YAMLError as e:
            raise RegistryError(f"{path}: invalid YAML: {e}") from e
        if data is not None and not isinstance(data, dict):
            raise RegistryError(f"{path}: top level must be a mapping")
        registry = cls.from_dict(data, environ)
        registry.revision = config_revision(raw)
        return registry


def port_issues(
    services: Sequence[Service], reserved: Mapping[int, str] | None = None
) -> dict[str, str]:
    """What's wrong with each service's `port:` (D32), by service id: Hestia's
    own listeners (`reserved`, e.g. `{8080: "the proxy"}`), a port another
    service has too (all of them get it: any may be the edit), or the port of
    a loopback upstream (a tunnel's local end): Hestia would take it first
    and proxy to itself."""
    reserved = reserved or {}
    owners: dict[int, list[str]] = {}
    for s in services:
        if s.port is not None:
            owners.setdefault(s.port, []).append(s.id)
    local = {
        _upstream_port(s): s.id
        for s in services
        if _is_loopback(urlsplit(s.upstream_base).hostname)
    }
    issues: dict[str, str] = {}
    for s in services:
        if s.port is None:
            continue
        others = [o for o in owners[s.port] if o != s.id]
        if s.port in reserved:
            issues[s.id] = f"{s.port} is {reserved[s.port]}'s"
        elif others:
            issues[s.id] = f"{s.port} is also set on " + ", ".join(map(repr, others))
        elif s.port in local:
            issues[s.id] = f"{s.port} is the local port of {local[s.port]!r}'s upstream"
    return issues


def _upstream_port(s: Service) -> int:
    parts = urlsplit(s.upstream_base)
    return parts.port or (443 if parts.scheme == "https" else 80)


def _issues(e: ValidationError) -> list[ConfigIssue]:
    """The validation problems as `(loc, msg)`: `loc` relative to the service
    body with indices as strings, `msg` without Pydantic's "Value error, "."""
    return [
        ConfigIssue(
            tuple(str(p) for p in err["loc"]), err["msg"].removeprefix("Value error, ")
        )
        for err in e.errors()
    ]


def _errors(e: ValidationError) -> str:
    """Compact, user-facing validation messages: `field: message; ...`."""
    parts = []
    for issue in _issues(e):
        loc = ".".join(issue.loc)
        parts.append(f"{loc}: {issue.msg}" if loc else issue.msg)
    return "; ".join(parts)
