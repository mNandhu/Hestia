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

**Health path** — path on the upstream that answers 2xx when the Service is ready.
A **health probe** is one GET to it. Owner: `services/health_probe.py`.

**Proxy route** — `/services/<id>/<path>`. Transparent: method, path, query,
headers and body pass through; only hop-by-hop headers are stripped and
`X-Forwarded-*` added. Owner: `api/proxy.py` → `services/proxy_stream.py`.

**Streaming** — bodies are relayed chunk by chunk in both directions, never
buffered. Required for LLM tokens and SSE.

**In flight** — a proxied request from admission until its response stream is
closed (finished, failed, or client gone): it holds a **Lease**. Counted per
Service instance. Owner: `services/activity.py` (`ServiceActivity`), updated by
the lifecycle.

**Activity** — per-instance `in_flight` count and `last_activity` time. **Idle
for** = seconds since the last request ended; always 0 while anything is in flight.

**Runtime** — everything one running process shares (settings, registry,
upstream HTTP client, command runner, service instances, background tasks), on
`app.state.runtime`. No module singletons. Owner: `services/runtime.py`.

**Service instance** — one Service's driver, health check, lifecycle and load-time
**problems** (e.g. a missing executable). Leases, activity and operations hang off
the instance, not the id (D19). Owner: `services/service_instance.py`.

**Settings** — process settings from env (`HESTIA_*`) / `.env`. Not the
registry. Owner: `core/config.py`.

## Lifecycle (phase 2)

**Driver** — how a Service is started/stopped. A driver only *initiates*
start/stop; readiness is Hestia's call (health check). `none`: proxy only, Hestia
never starts, stops or observes it. `command`: runs argv lists (`start`, `stop`,
optional `status`) — SSH, systemd, docker CLI, tmux, `ansible-playbook`. Later:
`docker`, `http`. Only Services with a real driver can be woken or put to sleep.
Owner: `services/driver_base.py` (`Driver`, `NoneDriver`),
`services/driver_command.py` (`CommandDriver`).

**Start / stop / status command** — argv lists run without a shell, bounded by
`command_timeout_s` and the global `max_commands` cap. Exit 0 = success (for
`status`: running). Start must return once the service is launched in the
background. Commands should be idempotent. Owner: `services/command_runner.py`.

**Readiness** — when a starting Service counts as `ready`, by mode: `http`
(health probe passes), `tcp` (port accepts connections; default with
`health_path: null`), `command` (`status` exit 0), `none` (assumed once start
exits 0; shown as *ready assumed*). Owner: `services/health_check.py` (`ServiceHealth`).

**Observation** — one look at whether a Service is up: `running`, `stopped` or
`unknown`. Only a definite answer counts: connection refused or a `status` exit
in `stopped_exit_codes` (default 3) is `stopped`; timeouts, 5xx, ssh failures are
`unknown`. Owner: `services/health_check.py`.

**Lease** — a request's claim on a `ready` Service, taken under the service lock
and released exactly once (from admission until the response is closed). A stop
can only be claimed when no leases are held. Owner:
`services/lifecycle_service.py` (`Lease`); held by `services/proxy_stream.py`
(`ProxyResponse`).

**Lifecycle state** — `cold → starting → ready → stopping → cold`, plus `failed`
and `unknown` (last observation undecided). One owner object per Service instance
holds the state, lock and the one running operation. Owner:
`services/lifecycle_service.py` (`ServiceLifecycle`).

**Wake** — starting a cold Service because a request arrived; requests wait
(bounded by **start timeout**, at most `max_waiting` of them) until readiness
passes. A bodyless request whose client disconnects frees its slot at once.
Owner: `services/lifecycle_service.py` (`acquire`); disconnect watch in
`services/proxy_stream.py` (`admit`).

**Idle timeout** — a Service with a driver is stopped once *idle for* exceeds it.
The **idle monitor** checks every `HESTIA_IDLE_CHECK_INTERVAL_S` (default 5 s).
Owner: `services/lifecycle_tasks.py` (`idle_monitor`).

**Boot reconciliation** — at startup each Service with a driver is observed in the
background and adopted: running → `ready` (idle clock starts then), stopped →
`cold`, undecided → `unknown`. Serving never waits for it. Owner:
`services/lifecycle_tasks.py` (`reconcile_at_boot`).

**Stopped** — stop command exited 0 *and* a short check observes `stopped`;
otherwise the Service goes to `unknown`. Owner: `services/lifecycle_service.py`.

**Cooldown** — after a failed start, requests get 503 `start_cooldown` (with
`Retry-After`) for an exponentially growing time instead of retrying the start.
Owner: `services/lifecycle_service.py`.

## Proxy errors (`api/proxy.py`)

| kind | HTTP | meaning |
|---|---|---|
| `unknown_service` | 404 | no Service with that id |
| `upstream_unreachable` | 502 | connect failed / transport error before the response |
| `upstream_timeout` | 504 | upstream accepted but went silent past `read_s` |
| `queue_full` | 503 | `max_waiting` requests already wait for this Service to start |
| `start_failed` | 503 | the start this request waited on failed (body: `error.kind`, `error.exit_code`; never command output) |
| `start_timeout` | 503 | not `ready` within `start_timeout_s` of the request's arrival |
| `start_cooldown` | 503 | a start failed recently; `Retry-After` says when to retry |
| `state_unknown` | 503 | can't tell whether the Service is running, so Hestia won't start it |

A failure *after* response bytes started aborts the client connection; it is
never turned into a clean (truncated) response.
