"""Response models shared by management routes and the SSE stream (D15).

`service_view(instance)` is the one rendering of a service's live state: the
REST views, control results and SSE `snapshot`/`service.updated` events all use
it. Views never carry command output (D16).
"""

import time
from typing import Literal

from pydantic import BaseModel, Field

from hestia.services.driver_base import (
    Observation,
    ObservationSource,
    ObserveResult,
    OperationError,
    OperationErrorKind,
)
from hestia.services.events import ActionRecord, ControlAction
from hestia.services.history import (
    ConfigChangeRecord,
    History,
    OperationOutcome,
    OperationRecord,
    OperationTrigger,
)
from hestia.services.lifecycle_service import (
    IdleCommandState,
    LifecycleErrorKind,
    LifecycleState,
    OperationKind,
)
from hestia.services.registry import DriverKind, ReadinessMode
from hestia.services.service_instance import ServiceInstance
from hestia.services.service_options import Option, OptionsRead
from hestia.services.upstream_tunnel import Tunnel


class ObservationView(BaseModel):
    """The last look at whether the service is up (D18)."""

    state: Observation
    source: ObservationSource
    detail: str | None
    status_code: int | None
    exit_code: int | None
    age_s: float


class OperationErrorView(BaseModel):
    """The last failed start/stop. No command output (D16)."""

    kind: OperationErrorKind
    message: str
    exit_code: int | None
    hint: str | None


class ServiceProblemView(BaseModel):
    """A config problem found at load, e.g. a missing executable (P2.17)."""

    kind: str
    purpose: str
    message: str
    hint: str | None


class IdleCommandView(BaseModel):
    """The lighter step before the idle stop (D33), once per idle period."""

    after_s: float = Field(description="Seconds of idle time before it runs.")
    state: IdleCommandState = Field(
        description="`waiting` until it runs; its result lasts until the next activity."
    )


class TunnelView(BaseModel):
    """The command that keeps a service's upstream reachable (D30)."""

    up: bool = Field(description="True while its local end accepts connections.")
    age_s: float = Field(description="Seconds since it last came up or went down.")
    last_error: str | None = Field(
        description="Why it is down, without command output. Null while it is up "
        "and before its first failure."
    )


class ArgumentView(BaseModel):
    """A value chosen for a service's commands (D41)."""

    name: str
    label: str
    value: str = Field(description="In use now, or from the next start on.")
    default: str
    choices: list[str] = Field(
        description="The values it can have. Empty: typed freely."
    )


class OptionView(BaseModel):
    """A combination a `choose` command offers (D43)."""

    label: str = Field(description="For people, e.g. `compute3, GPU 1`.")
    node: str | None
    arguments: dict[str, str]
    reason: str | None = Field(description="Why, in the command's own words.")


class OptionsView(BaseModel):
    """One answer of a service's `choose` command (D43)."""

    options: list[OptionView] = Field(
        description="Best first. An automatic start uses the first one."
    )
    note: str | None = Field(
        description="What the command said about the answer as a whole."
    )
    error: OperationErrorView | None = Field(description="Why the command failed.")
    output: str = Field(description="What a failed command printed. Plain text.")
    age_s: float = Field(description="Seconds since the command answered.")


class ServiceView(BaseModel):
    id: str
    upstream: str
    health_path: str | None
    # Its own listener port, where it's served at the root (D32), if any.
    port: int | None
    driver: DriverKind
    # Lifecycle state; None for driver `none` (Hestia doesn't track it).
    state: LifecycleState | None
    state_age_s: float | None
    in_flight: int
    # Of `in_flight`, proxied websockets that are open.
    open_sockets: int
    # The action whose stop is waiting for in-flight requests and open sockets
    # to end (a restart's stop phase is `restart`), or None. The same action
    # with `force=true` skips the wait and closes the sockets.
    draining: Literal["stop", "restart"] | None
    waiting: int
    idle_s: float
    idle_timeout_s: float | None
    idle_command: IdleCommandView | None
    start_timeout_s: float | None
    # Median of the recent good starts; None before the first one.
    usual_start_s: float | None
    max_waiting: int | None
    readiness: ReadinessMode
    # `ready` came from readiness `none`: nothing was checked (D22).
    ready_assumed: bool
    last_observation: ObservationView | None
    last_error: OperationErrorView | None
    # Seconds until a request may trigger another start after failures.
    cooldown_s: float
    current_operation: OperationKind | None
    # Kept off (D34): requests don't start it until it's started or resumed.
    held: bool
    tunnel: TunnelView | None
    # The machines it can run on and the one in use (D40); none without `nodes`.
    nodes: list[str]
    node: str | None
    # It is up, or on its way up or down: moving it takes a restart.
    node_locked: bool
    # The values chosen for its commands (D41), and whether it takes a restart
    # to change them.
    arguments: list[ArgumentView]
    arguments_locked: bool
    # With a `choose` command (D43): whether it decides node and arguments at
    # each start, or the owner pinned them. None without one.
    automatic: bool | None
    # Why it runs, or last started, where it did, as that command put it.
    choice_reason: str | None
    # It has a `logs` command (D39): `GET .../logs` answers.
    has_logs: bool
    problems: list[ServiceProblemView]


class LogsView(BaseModel):
    """Recent lines of a service's own log (D39)."""

    output: str = Field(description="Plain text, oldest line first.")
    truncated: bool = Field(description="True if older output was left out.")
    error: OperationErrorView | None = Field(
        description="Why the command failed. `output` may still hold what it printed."
    )
    duration_s: float


class HealthView(BaseModel):
    id: str
    ok: bool
    status_code: int | None
    latency_ms: float
    error: str | None


def observation_view(o: ObserveResult | None) -> ObservationView | None:
    if o is None:
        return None
    return ObservationView(
        state=o.state,
        source=o.source,
        detail=o.detail,
        status_code=o.status_code,
        exit_code=o.exit_code,
        age_s=round(time.monotonic() - o.at, 1),
    )


def error_view(e: OperationError | None) -> OperationErrorView | None:
    if e is None:
        return None
    return OperationErrorView(
        kind=e.kind, message=e.reason or str(e), exit_code=e.exit_code, hint=e.hint
    )


def tunnel_view(t: Tunnel | None) -> TunnelView | None:
    if t is None:
        return None
    return TunnelView(up=t.up, age_s=round(t.age_s(), 1), last_error=t.last_error)


def idle_command_view(inst: ServiceInstance) -> IdleCommandView | None:
    s = inst.service
    if not s.has_driver or s.idle_command is None or s.idle_command_after_s is None:
        return None
    return IdleCommandView(
        after_s=s.idle_command_after_s, state=inst.lifecycle.idle_command_state
    )


def argument_views(inst: ServiceInstance) -> list[ArgumentView]:
    if inst.arguments is None:
        return []
    values = inst.arguments.values
    return [
        ArgumentView(
            name=name,
            label=a.label or name,
            value=values[name],
            default=a.initial,
            choices=a.choices,
        )
        for name, a in inst.arguments.definitions.items()
    ]


def option_view(option: Option) -> OptionView:
    return OptionView(
        label=option.label,
        node=option.choice.node,
        arguments=dict(option.choice.arguments),
        reason=option.reason,
    )


def options_view(read: OptionsRead) -> OptionsView:
    return OptionsView(
        options=[option_view(o) for o in read.options],
        note=read.note,
        error=error_view(read.error),
        output=read.output,
        age_s=round(read.age_s, 1),
    )


def service_view(inst: ServiceInstance, history: History) -> ServiceView:
    s, lc = inst.service, inst.lifecycle
    return ServiceView(
        id=s.id,
        upstream=s.upstream_base,
        health_path=s.health_path,
        port=s.port,
        driver=s.driver,
        state=lc.state if lc.manages_lifecycle else None,
        state_age_s=round(lc.state_for(), 1) if lc.manages_lifecycle else None,
        in_flight=lc.in_flight,
        open_sockets=lc.open_sockets,
        draining=(("restart" if inst.restarting else "stop") if lc.draining else None),
        waiting=lc.waiting,
        idle_s=round(lc.idle_for(), 1),
        idle_timeout_s=s.idle_timeout_s if s.has_driver else None,
        idle_command=idle_command_view(inst),
        start_timeout_s=s.start_timeout_s if s.has_driver else None,
        usual_start_s=history.usual_start_s(s.id) if s.has_driver else None,
        max_waiting=s.max_waiting if s.has_driver else None,
        readiness=s.readiness_mode,
        ready_assumed=lc.ready_assumed,
        last_observation=observation_view(lc.last_observation),
        last_error=error_view(lc.last_error),
        cooldown_s=round(lc.cooldown_remaining_s(), 1),
        current_operation=lc.current_operation,
        held=lc.held,
        tunnel=tunnel_view(inst.upstream.tunnel),
        nodes=[] if inst.nodes is None else list(inst.nodes.all),
        node=None if inst.nodes is None else inst.nodes.current,
        node_locked=inst.nodes is not None and lc.choice_locked,
        arguments=argument_views(inst),
        arguments_locked=inst.arguments is not None and lc.choice_locked,
        automatic=None if inst.options is None else inst.options.automatic,
        choice_reason=None if inst.options is None else inst.options.reason,
        has_logs=s.logs is not None,
        problems=[
            ServiceProblemView(
                kind=p.kind, purpose=p.purpose, message=p.message, hint=p.hint
            )
            for p in inst.problems
        ],
    )


class OperationRecordView(BaseModel):
    """A finished start or stop (history, SSE `operation.finished`)."""

    service_id: str
    kind: Literal["start", "stop"]
    trigger: OperationTrigger
    started_at: float  # unix time
    duration_s: float
    outcome: OperationOutcome
    final_state: LifecycleState
    error: OperationErrorView | None
    force: bool
    choice: OptionView | None = Field(
        description="What the `choose` command decided for this start, if it did."
    )


def operation_record_view(rec: OperationRecord) -> OperationRecordView:
    return OperationRecordView(
        service_id=rec.service_id,
        kind=rec.kind,
        trigger=rec.trigger,
        started_at=rec.started_at,
        duration_s=round(rec.duration_s, 3),
        outcome=rec.outcome,
        final_state=LifecycleState(rec.final_state),
        error=error_view(rec.error),
        force=rec.force,
        choice=None if rec.choice is None else option_view(rec.choice),
    )


class ConfigChangeView(BaseModel):
    """A config rewrite through the API (history, SSE `config.changed`)."""

    at: float  # unix time
    revision_before: str | None
    revision_after: str
    added: list[str]
    removed: list[str]
    changed: dict[str, list[str]]


def config_change_view(rec: ConfigChangeRecord) -> ConfigChangeView:
    return ConfigChangeView(
        at=rec.at,
        revision_before=rec.revision_before,
        revision_after=rec.revision_after,
        added=list(rec.added),
        removed=list(rec.removed),
        changed={k: list(v) for k, v in rec.changed.items()},
    )


# --- SSE payloads (`GET /api/v1/events`, D23) ---------------------------------
# Each is the `data:` JSON of one SSE event; the event name is in the comment.
# `v` is `EVENTS_VERSION`; `seq` is the bus sequence number (also the SSE `id`).


class SnapshotEvent(BaseModel):
    """`event: snapshot` — first event on every connect: the full current state.
    Later deltas have `seq` > this one's."""

    v: int
    seq: int
    services: list[ServiceView]
    # Service id -> its last 10 finished operations, oldest first. Every
    # current service has a key.
    operations: dict[str, list[OperationRecordView]]
    # Hash of the config file the registry was loaded from; None if not file-based.
    config_revision: str | None


class ServiceUpdatedEvent(BaseModel):
    """`event: service.updated` — the service's current view (rendered when
    sent, so it is never older than the event's `seq`)."""

    v: int
    seq: int
    service: ServiceView


class ServiceRemovedEvent(BaseModel):
    """`event: service.removed` — the service left the registry."""

    v: int
    seq: int
    service_id: str


class ActionRecordView(BaseModel):
    """How a control action ended (SSE `action.finished`). Not an operation
    record: an action may run no start or stop, or both (restart)."""

    action_id: str = Field(description="The `action_id` from the control response.")
    service_id: str
    action: ControlAction
    ok: bool = Field(description="True if the action finished successfully.")
    error: OperationErrorView | None = Field(
        description="The start or stop that failed, if one did."
    )
    refused: LifecycleErrorKind | None = Field(
        description="Set if the lifecycle refused the action (e.g. `state_unknown`)."
    )


def action_record_view(rec: ActionRecord) -> ActionRecordView:
    return ActionRecordView(
        action_id=rec.action_id,
        service_id=rec.service_id,
        action=rec.action,
        ok=rec.ok,
        error=error_view(rec.error),
        refused=rec.refused,  # type: ignore[arg-type]
    )


class ActionFinishedEvent(BaseModel):
    """`event: action.finished` — a control action ended (after a 202, its
    end). The service's state follows in a `service.updated`."""

    v: int
    seq: int
    action: ActionRecordView


class OperationFinishedEvent(BaseModel):
    """`event: operation.finished` — a start or stop ended."""

    v: int
    seq: int
    operation: OperationRecordView


class ConfigChangedEvent(BaseModel):
    """`event: config.changed` — the config was rewritten through the API."""

    v: int
    seq: int
    change: ConfigChangeView


class ResetEvent(BaseModel):
    """`event: reset` — final event before the server closes the stream:
    reconnect to get a fresh snapshot. (Sent when the client fell too far behind.)"""

    v: int
    reason: Literal["overflow"]


# Every payload the stream can carry, for the OpenAPI document.
StreamEvent = (
    SnapshotEvent
    | ServiceUpdatedEvent
    | ServiceRemovedEvent
    | OperationFinishedEvent
    | ActionFinishedEvent
    | ConfigChangedEvent
    | ResetEvent
)
