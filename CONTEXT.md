# Hestia glossary

Names used in code, docs and UI. Keep them in sync with the code: if a term is
renamed in code, rename it here in the same commit. Each term names the module
that owns it.

## Core

**Service** — one upstream Hestia fronts, identified by a lowercase **service id**
(`ollama`, `simple-fastapi`). Declared in the registry; immutable at runtime.
Owner: `services/registry.py` (`Service`).

**Registry** — the set of Services, loaded from the **registry file**
(`hestia.yml`, path from `HESTIA_CONFIG_FILE`). Never holds secrets.
Owner: `services/registry.py` (`Registry`).

**Upstream** — a Service's base URL. The proxy appends the path after
`/services/<id>` to it, keeping any base path (`http://h/base` + `/x` → `http://h/base/x`).
The URL must omit userinfo, query and fragment.

**Health path** — path on the upstream used for HTTP readiness. A **health
probe** sends one GET and checks `health_ok_status` if configured, otherwise
accepts any 2xx. The on-demand health check uses TCP when `health_path` is null.
Owner: `services/health_check.py`. The registry rejects control characters in
`health_path`.

**Tunnel** — a command Hestia keeps running for a Service (`tunnel:`, e.g.
`ssh -N -L`), whose local end the upstream names (D30). Not a lifecycle
operation: it runs while the Service is configured and is restarted when it exits.
The service view says whether it is up and why not.

**Wake page** — the "starting up" page a browser gets for a page load of a
sleeping managed Service (D31). It wakes the Service in the background and
reloads into it once it's ready. API calls and websockets still wait.

**Service port** — a Service's own listener (`port:`, D32): the Service at the
root of `hestia:<port>`, for apps that break under `/services/<id>/`. Requests
there go the Proxy route's way; that route keeps working too.

**Service name** — `<id>.<HESTIA_SERVICE_DOMAIN>` on the proxy's port (D35): the
Service at the root of that host name. **Public hosts** (`HESTIA_PUBLIC_HOSTS`)
are the only other names the proxy then answers to. Owner: `api/hosts.py`.

**Proxy route** — `/services/<id>/<path>`. Forwards the method, raw path suffix
when available, query and streaming body. It strips hop-by-hop headers and
Hestia's session cookies, and sets its own forwarding headers: the peer's
address starts a fresh `X-Forwarded-For` chain, and the actual scheme and `Host`
become `X-Forwarded-Proto` and `X-Forwarded-Host`. A **trusted proxy** peer
(`HESTIA_TRUSTED_PROXIES`) instead keeps its incoming chain, which gets the peer
appended, and its proto and host. Owner: `api/proxy.py` →
`services/proxy_stream.py`.

**Streaming** — bodies are relayed chunk by chunk in both directions, never
buffered. Required for LLM tokens and SSE.

**In flight** — a proxied request from admission until its response stream is
closed (finished, failed, or client gone): it holds a **Lease**. A proxied
websocket is in flight from admission until either side closes it. Counted per
Service instance. Owner: `services/activity.py` (`ServiceActivity`), updated by
the lifecycle.

**Activity** — per-instance `in_flight` count and `last_activity` time. **Idle
for** is the time since `last_activity`, or 0 while a request is in flight.

**Runtime** — everything one running process shares (settings, registry,
upstream HTTP client, command runner, service instances, background tasks), on
`app.state.runtime`. No module singletons. Owner: `services/runtime.py`.

**Service instance** — one Service's driver, health check, lifecycle and load-time
**problems** (e.g. a missing executable). Leases, activity and operations hang off
the instance, not the id (D19). The instance holds the one current Service
definition; its driver, health check and lifecycle read it when they act, so a
tuning edit (`rebind`) replaces it in one place, and a relinquished instance keeps
its own. Owner: `services/service_instance.py`. The set of
running instances, and the one synchronous step that applies a config edit to them
(`reconfigure`), belong to `InstanceSet` (`services/instance_set.py`).

**Settings** — process settings from env (`HESTIA_*`) / `.env`. Not the
registry. Owner: `core/config.py`.

## Lifecycle (phase 2)

**Driver** — how a Service is started/stopped. A driver only *initiates*
start/stop; readiness is Hestia's call (health check). `none`: proxy only, with
an on-demand health check. `command`: runs argv lists (`start`, `stop`, optional
`status`) — SSH, systemd, docker CLI, tmux, `ansible-playbook`. `docker`: an
existing container, through the Docker Engine API. `process`: a child process of
Hestia's own (D36). `http`: a **start request** and a **stop request** (D37).
Only Services with a real driver can be woken or put to sleep.
Owner: `services/driver_base.py` (`Driver`, `NoneDriver`) and
`services/driver_<kind>.py`.

**Exact state** — what the `docker` and `process` drivers report without a
`status` command. It outranks a readiness check that something else answered.

**Wake-on-LAN** — waking a Service's machine before its start (`wake_on_lan`,
D38). Putting the machine to sleep is the Service's own stop.
Owner: `services/driver_waking.py` (`WakingDriver`), around the real driver.

**Start / stop / status command** — argv lists run without a shell, bounded by
`command_timeout_s` after a slot opens under the global `max_commands` cap. Exit
0 = success (for `status`, running). Start must return once the service is
launched in the background. It shares `start_timeout_s` with readiness, including
the slot wait, setup and spawn. A start that times out after it may have run, or
exits on a signal, may already have launched the service. Commands should be
idempotent. Owner: `services/command_runner.py`.

**Readiness** — the check that admits a managed Service to `ready`, including
late starts, boot and recovery. Modes are `http` (health probe passes), `tcp`
(port accepts connections, the default with `health_path: null`), `command`
(`status` exit 0 must mean serving) and `none` (*ready assumed* after an on-time
start exit 0, or after liveness finds it running during an assessment).
Owner: `services/health_check.py` (`ServiceHealth`).

**Observation** — a look that reports `running`, `stopped` or `unknown`.
An **assessment** checks readiness first and uses **liveness** if readiness fails
or is `none`. Liveness uses `status` if configured, otherwise TCP. TCP reports
`stopped` when all addresses refuse the connection. For `status`, 0 means
`running` and an exit in `stopped_exit_codes` (default `[3]`) means
`stopped`. Timeouts, other status exits and non-matching HTTP readiness
responses give `unknown` for that look; with `wake_on_lan`, no answer from the
address means `stopped` (the machine is asleep). Use a `status` command when several
services share a port, so stop confirmation can identify the service.
Owner: `services/health_check.py`.

**Idle command** — an optional lighter step before the idle stop
(`idle_command`, `idle_command_after_s`, D33), such as freeing GPU memory. It
runs once per idle period on a `ready`, unused Service, which stays `ready` and
keeps serving. It is not activity and not an operation; a failure is only logged.
Owner: `services/lifecycle_service.py` (`run_idle_command_if_due`).

**Logs command** — an optional command on any Service (`logs`, D39) that prints
its recent log lines and exits. It runs only when a management client asks, never
wakes the Service and is not activity.
Owner: `services/runtime.py` (`read_logs`), text cleanup in `services/service_logs.py`.

**Node** — one of the machines a Service with `nodes` can run on (D40), named as
`{node}` in its commands. The one in use changes only while the Service is down
(`node_locked` otherwise) or when it is found running on another. The choice is
kept in `hestia.state.json`; it is a preference, not a record of what runs.
Owner: `services/service_nodes.py`, changed through `services/lifecycle_service.py`
(`choose`, `stop(choice=)`).

**Argument** — a value the owner chooses for a Service's commands (`arguments`,
D41), named as `{name}` in them, such as the GPU to use. Like the Node it changes
only while the Service is down, or with a restart, and is kept in
`hestia.state.json`. A `Choice` is a node and argument values picked together.
Owner: `services/service_arguments.py`, changed through
`services/lifecycle_service.py`; saved by `services/state_store.py`.

**Option** — a combination of node and argument values a Service's `choose` command
offers (D43), best first, with an optional reason. A Service is *automatic* when a
start uses the first Option, *pinned* once its owner chose; a pick on the
starting-up page counts for one start.
Owner: `services/service_options.py`, changed through
`services/lifecycle_service.py`; the pin is saved by `services/state_store.py`.

**Cancelled start** — a start ended by a stop or restart (D42). A stop refuses the
requests that waited on it (`start_cancelled`); a restart keeps them waiting.
Owner: `services/lifecycle_service.py` (`_cancel_start`).

**Hold** — "Keep off" in the dashboard (D34): requests get 503 `held` instead of
starting the Service, until it is resumed or started by hand. In memory only.
Owner: `services/lifecycle_service.py` (`hold`, `resume`).

**Lease** — a request's claim on a Service, taken under the service lock for
managed Services once `ready` and released exactly once (from admission until
the response is closed). An idle stop requires zero leases. A manual stop closes
admission and drains existing leases, or skips the drain with `force=true`. Owner:
`services/lifecycle_service.py` (`Lease`); held by `services/proxy_stream.py`
(`ProxyResponse`).

**Lifecycle state** — `cold → starting → ready → stopping → cold`, plus `failed`
and `unknown` (last assessment undecided or a stop unconfirmed). A `failed`
Service may owe a stop if seen up without readiness, or one follow-up look if
a failed start could still take effect after the Service was seen down. One
owner per Service instance holds the state, lock and the running operation. Owner:
`services/lifecycle_service.py` (`ServiceLifecycle`).

**Wake** — starting a cold Service because a request arrived; requests wait
(bounded by **start timeout**, at most `max_waiting` of them) until readiness
passes. A bodyless request whose client disconnects frees its slot at once.
Owner: `services/lifecycle_service.py` (`acquire`); disconnect watch in
`services/proxy_stream.py` (`admit`).

**Idle timeout** — the **idle monitor** checks every `HESTIA_IDLE_CHECK_INTERVAL_S`
(default 5 s). Once a managed Service has been idle for at least its timeout,
the monitor can stop it if it is `ready` or owes a stop, with no leases, waiters
or operation in progress. It also reassesses `unknown` Services once per idle
timeout, and Services that owe a look (`failed`, or `cold` after a stop since)
one idle timeout after the failed start. After a start that may still take
effect, that look (or the first recheck of the `unknown` it left) also waits
out the start timeout the launch had; a later edit can't shorten that. An owed
look that still sees the Service down leaves it as it is and clears the
obligation. `idle_timeout_s: null` skips these background checks.
Owner: `services/lifecycle_tasks.py` (`idle_monitor`).

**Boot reconciliation** — the gateway assesses each managed Service in the
background at startup. Ready → `ready` (idle clock starts then), up without
readiness → `failed` owing a stop, down → `cold`, undecided → `unknown`.
Startup proceeds while the assessments run. Owner:
`services/lifecycle_tasks.py` (`reconcile_at_boot`).

**Stopped** — after exit 0, liveness must confirm `stopped` within
`stop_confirm_s` or the Service goes to `unknown` with `stop_unconfirmed`.
After a stop command error, an assessment that sees `stopped` still counts as
success and keeps the command error as `last_error`. Otherwise the stop fails
and the assessment settles the state: `ready` if readiness passed, `failed`
owing a stop if up without readiness, or `unknown` if undecided.
Owner: `services/lifecycle_service.py`.

**Cooldown** — a failed start backs off exponentially up to a cap. When a
request would claim a new start or observation during the cooldown, it gets
503 `start_cooldown` with `Retry-After` and the last error when present. Manual
starts bypass the cooldown. Entering `ready`, including after a late readiness
success, clears it. Owner: `services/lifecycle_service.py`.

## Management (phase 3)

**Reservation** — an accepted control action pins its Service instance until
the action finishes. A restart uses the same instance for stop and start.
Owner: `services/runtime.py`.

**Relinquish** — retire a removed or replaced instance and leave its upstream
as it is. Existing leases finish on the old instance, which cannot initiate a
new wake and no longer speaks for its id: its report channel is cut. Owner:
`ServiceInstance.relinquish` (`services/service_instance.py`), called by
`InstanceSet.reconfigure`.

**Report channel** — an instance's one path into history, metrics and the event
bus: its lifecycle's state changes, its finished operations and its proxied
requests. The instance set opens it when it builds the instance and cuts it at
relinquish, so only the id's current instance reports. Owner: `ReportChannel`
(`services/service_instance.py`), wired by `InstanceSet`.

**Operation record** — one per start or stop the lifecycle ran (ok, error or
cancelled), the only source of history, wake and stop metrics, and
`operation.finished`. A control action that runs no operation adds none: its
outcome is the response, or after a 202 the SSE `action.finished` with the
response's `action_id` (D23). Owner: `services/lifecycle_service.py`.

**Edit tier** — the permission needed to change a service field through the
API. `HESTIA_CONFIG_EDITS` selects the highest allowed tier (`tuning`, `routing`,
`exec`), or `off` to disable writes. Adding or removing a service requires
`routing`. Fields set on a new service also need their own tiers.
Owner: `services/registry.py` (`FIELD_TIERS`).

**Revision** — hash of the registry file bytes. `GET /api/v1/config` returns
the disk revision as `revision` and `ETag`; writes send it in `If-Match`.
`running_revision` is the hash of the file the gateway last loaded and can
differ after a hand edit. It is null if the gateway loaded no file.
Owner: `services/config_store.py`.

**Event bus** — in-memory fan-out of numbered service, operation and config
changes. The SSE route starts each connection with a fresh snapshot, then
streams changes. Owner: `services/events.py` (`EventBus`).

**Session** — the dashboard's signed, expiring HttpOnly cookie, issued by
`POST /api/v1/session` in exchange for the API key. Key rotation invalidates
existing cookies. Owner: `services/session_tokens.py`, used by `api/session.py`.

## Proxy errors (`api/proxy.py`)

| kind | HTTP | meaning |
|---|---|---|
| `unknown_host` | 421 | `HESTIA_PUBLIC_HOSTS` is set and the request came under another name |
| `unknown_service` | 404 | no Service with that id |
| `upstream_unreachable` | 502 | connect failed / transport error before the response |
| `upstream_timeout` | 504 | non-connect timeout before upstream response headers, including pool, write or read timeout |
| `queue_full` | 503 | `max_waiting` requests already wait for admission to this Service |
| `start_failed` | 503 | the start this request waited on failed (body: `error.kind`, `error.exit_code`; never command output) |
| `start_timeout` | 503 | the request's `start_timeout_s` admission wait expired |
| `start_cooldown` | 503 | a start failed recently; `Retry-After` says when to retry and `error` carries the last error kind and exit code when present |
| `held` | 503 | the Service is kept off (D34): a request doesn't start it until it is resumed or started by hand |
| `state_unknown` | 503 | can't tell whether the Service is running, so Hestia won't start it |
| `shutting_down` | 503 | lifecycle admission closed or the operation it was waiting for was cancelled during shutdown |
| `reconfigured` | 503 | the old instance was replaced or removed before it could claim a start or observation; retry against the current registry |

The management API also returns 503 `shutting_down` for a config write refused
while the runtime is closing.

A failure *after* response bytes started aborts the client connection; it is
never turned into a clean (truncated) response.
