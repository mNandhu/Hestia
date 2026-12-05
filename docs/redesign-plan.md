# Hestia redesign plan

- **Date started:** 2026-11-09
- **Status:** Phase 1 done (initial commit); Phase 2 next (driver model revised and
  adversarially reviewed 2026-12-04)
- **Glossary:** `CONTEXT.md`
- **Tracker:** `docs/TRACKER.md` — item-level status lives there, not here

## Why

The legacy Hestia (`Hestia-Legacy-v2` on GitHub, 50 commits, last 2026-07) grew from a
Spec-Kit task list into a 1,450-line `app.py`, and its core behaviors were broken:

- Requests to a cold service were never actually held — the queue Future was
  created but never awaited (`app.py:219`, `:811`).
- "Start" marked a service ready even when its health probe failed (`app.py:1184-1229`).
- "Streaming" buffered whole responses before sending.
- Idle shutdown ran in a thread that re-read the YAML every 25 ms and mutated
  shared state without a lock; a failed Semaphore start left a service "starting" forever.
- The HEAD of `feat/frontend` (86b828b) committed stash-conflict markers; the app didn't import.
- Setup was too heavy to use: it needed a separate Semaphore server (or, in the
  older generation, a custom task-runner API) just to start a service.

The local clone `../Hestia-Legacy` is the *older* generation (Jun–Aug 2025:
task-runner API, routing strategies), not v2. Neither is a source of code.

## What Hestia is

A small, standalone gateway that puts any HTTP service on a home lab behind one
stable address, starts it when a request arrives and stops it when idle. It is
generic: it knows nothing about any particular upstream. Ollama and ComfyUI are
the reference services we test against (streaming tokens; websockets and long
cold starts), not what Hestia is for.

Who realistically uses it (drives which drivers come first):

1. **One Docker/Compose host** — wants heavy containers stopped when idle.
2. **GPU desktop / second box** running AI services — wants VRAM and power back;
   already starts things over SSH (systemd, docker, tmux).
3. **Infra-as-code home-labbers** — already have Ansible playbooks/scripts.
4. **VM / automation users** (Proxmox, Home Assistant, webhooks) — start things via an HTTP API.
5. **Everyone, for some services** — just wants one stable URL in front of an always-on service.

Phase 1 scope: API clients (Ollama, OpenAI-style APIs, ComfyUI's API) and web apps
that work under a sub-path. Hestia does not rewrite root-relative redirects or HTML,
so a browser app that redirects to `/login` leaves the `/services/<id>` prefix.
Host-based routing (`<id>.hestia`) is the later answer (L6), not rewriting (D25).

Comparable tools: Sablier (scale-to-zero for containers behind Traefik/Caddy),
llama-swap (on-demand llama.cpp processes). Both are tied to one runtime; Hestia's
niche is any service, any host, any start mechanism, behind one small proxy.

## Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Rebuild in a new repo; legacy kept as archive | Little worth keeping; structure was the problem |
| D2 | Monorepo: `packages/backend` (FastAPI, uv), later `packages/frontend`, `packages/e2e` | Frontend and e2e slot in without restructuring |
| D3 | Proxy open on the tailnet; control/config API needs an API key. Proxy and management (API + dashboard) listen on **separate ports** (revised 2026-12-04, D16) | Tailnet is the perimeter; protect mutations; proxied apps must never share an origin with the dashboard |
| D4 | `hestia.yml` is the source of truth; the dashboard edits it atomically | Git-friendly, readable |
| D5 | Secrets only from env; never written to YAML | Legacy PUT /config leaked env secrets into YAML |
| D6 | Websocket proxy deferred to phase 5 | Not needed for current use |
| D7 | Per-service **driver**. Phase 2: `none`, `command`. Later: `docker`, `http`, maybe `process`. **No Semaphore driver** (revised 2026-12-04) | Hestia stays standalone; `command` covers SSH, systemd, docker CLI, tmux and Ansible (`ansible-playbook`) without a server in between; `http` will cover Semaphore/Proxmox/HA if anyone wants them |
| D8 | Idle = no requests **in flight** for `idle_timeout_s` | Never stop a service mid-stream |
| D9 | A driver only *initiates* start/stop. Readiness is decided by Hestia's health probe, the same for every driver | Keeps drivers tiny and swappable; no per-driver "is it done?" polling |
| D10 | `command` runs an argv list (no shell), with a timeout; exit 0 = success. Start must return (launch in background), never run the server in the foreground. Commands should be idempotent | Predictable, no quoting/injection surprises; `[sh, -c, "..."]` is the explicit opt-in to a shell |
| D11 | Stopped = stop command exited 0, then a short check that *observes* `stopped` (D18). If the check sees `running` or `unknown`, the service goes to `unknown`, not `cold`/`failed` | Exit code alone can lie; a failed probe isn't proof of shutdown |
| D12 | Child processes get a minimal env (`PATH`, `HOME`, `LANG`, `SSH_AUTH_SOCK`) plus the vars the service lists in `env:`. No `${VAR}` interpolation into argv | Secrets stay in env, never in YAML or on the command line (`ps`); Hestia's own secrets (`HESTIA_API_KEY`) never leak to children |
| D13 | Missing executables are a per-service problem, not a startup crash: `hestia check` and the service view report `executable_not_found` with an install hint (e.g. `ansible-playbook` → `uv tool install ansible-core`). Base image stays slim; an `-ansible` image variant is offered | Light by default; tools like Ansible are the user's choice, and failure should say how to fix it |
| D14 | Health check is optional: `health_path: null` disables HTTP probing; readiness then falls back to `tcp` (D22). Optional `status` command for things a probe can't see, e.g. tmux (exit codes in D18) | Some services have no health endpoint; tmux has no other way to report state |
| D15 | API is the product surface for the future dashboard: response/error models declared in FastAPI, stable `operationId`s, OpenAPI schema exported for generated TypeScript types; live state over SSE (`GET /api/v1/events`, details D23) | Frontend gets typed client for free and doesn't poll |
| D16 | The dashboard/API **can** create and edit services including commands and `env:` grants. Holding the API key = shell on every host Hestia reaches; it is protected as such: management on its own port (`HESTIA_ADMIN_PORT`), dashboard auth is an HttpOnly `SameSite=Strict` cookie (key never in JS storage), every config change kept in a bounded change history, `HESTIA_CONFIG_EDITS` limits which fields the API may change (D27). `SSH_AUTH_SOCK` passed only when a service opts in (`ssh_agent: true`). Raw command output only on authenticated endpoints; unauthenticated views and SSE carry the error kind + exit code | Editing from the UI is the point of the dashboard; the risk is made explicit and the key is kept out of reach of proxied apps |
| D17 | **Request lease.** Under the service lock a request either takes a lease (service `ready` → `in_flight += 1`) or waits; a stop is claimed only when leases == 0, closing admission atomically. A lease is released exactly once, including cancellation before the response starts (extends the `activity.end()` invariant) | Without it a waiter can see `ready` and be forwarded to a service that is stopping |
| D18 | **Observation** is tri-state: `running` / `stopped` / `unknown`. HTTP probe: 2xx (or `health_ok_status`) → running; connection refused → stopped; timeout, 5xx, DNS/route errors → unknown. `status` command: exit 0 → running; exit in `stopped_exit_codes` (default `[3]`, LSB "not running") → stopped; anything else (e.g. ssh 255) → unknown. Lifecycle state, last observation and last operation error are separate fields | A 503 or a tailnet outage must not read as "stopped" |
| D19 | **Ownership.** Activity, leases and operations hang off a per-service runtime *instance*, not the id. Config reload keeps the instance for unchanged definitions; a change to lifecycle fields (upstream, driver, commands, readiness) is rejected with 409 while that service has leases or a pending operation. Removed services are relinquished (left as they are; the UI warns). One Hestia per managed target — no cross-process coordination | Hot-swap must not corrupt counts or let an old instance stop the new one |
| D20 | **Command execution.** Each command runs in its own process group, stdin `/dev/null`, cwd = config directory; stdout/stderr drained concurrently into a bounded buffer (16 KiB tail). `command_timeout_s` → SIGTERM the group → 5 s grace → SIGKILL. A global cap on concurrent commands (default 4) with one slot reserved for stops. A start that times out or is interrupted is followed by an observation; if that can't decide, the service is `unknown`. Errors are typed: `executable_not_found`, `exec_failed`, `command_failed` (exit code), `command_timeout`. Executables are checked with a PATH lookup, never by running them. Unknown `env:` names are config errors. Docs note that `ssh host a b` is re-parsed by the remote shell | Commands are the riskiest moving part; bound every resource and every wait |
| D21 | **Waiting.** Each start/stop is one operation with one result, owned by the lifecycle and shielded from waiter cancellation. A waiter's total wait (including a stop in progress) is bounded by `start_timeout_s` from its arrival; its `max_waiting` slot is freed on success, failure, timeout or client disconnect, without reading the request body before admission | No stale wakeups from an old attempt; disconnected clients don't hold slots. Known gap: a request *with a body* that disconnects while waiting can't be noticed without reading its body (ASGI reports disconnect only via `receive()`), so it holds its slot until the start ends or `start_timeout_s` (2026-12-04) |
| D22 | **Readiness modes** (`readiness:`): `http` (default when `health_path` is set), `tcp` (port accepts connections; default when `health_path: null`), `command` (`status` exit 0, which must mean "serving"), `none` (assumed ready once start exits 0; shown as *assumed* in views) | "Process running" is not "HTTP serving"; the first request must not hit a closed port |
| D23 | **SSE.** On every connect and reconnect the stream starts with a full `snapshot` event, then typed deltas with a monotonic `seq` and a schema version; no replay (`Last-Event-ID` answered with a fresh snapshot). Heartbeat every 15 s; a slow consumer's bounded queue overflowing closes the stream (client reconnects → snapshot). Auth via the dashboard cookie (`EventSource` can't send headers) or the API-key header. Control routes return the final result of the operation (bounded by its timeout) and emit it on SSE. Recent operations: in-memory ring per service (last 50), lost on restart | Snapshot-on-connect removes every gap/replay edge case at homelab scale |
| D24 | **Owner policy.** Manual stop drains (closes admission, waits for leases) unless `force=true`; the next request wakes it again (a "keep off" hold is later, L5). Services found running at boot are adopted and idle-stopped — giving a service a driver is the opt-in; docs warn that traffic bypassing Hestia is invisible. Anyone on the tailnet may wake a service; failed starts back off (exponential cooldown, 503 `start_cooldown`) and wakes share the global command cap | Simple, predictable, matches homelab expectations |
| D25 | Root-relative redirects and HTML are never rewritten; sub-path-unaware browser apps get host-based routing later (L6) | Rewriting is a bottomless pit |
| D26 | **Management auth.** One principal, full access (no roles). Scripts send `Authorization: Bearer <key>` (constant-time compare). Dashboard: `POST /api/v1/session` exchanges the key for a stateless session cookie (HttpOnly, `SameSite=Strict`, expiry inside, HMAC-signed with a key derived from `HESTIA_API_KEY` — rotating the key ends all sessions); `DELETE` logs out; login attempts rate-limited. Cookies ignore ports, so the proxy port is the *same site*: every non-GET management request must be `application/json` **and** carry `Origin`/`Sec-Fetch-Site` matching the management origin, else 403 (pure ASGI middleware). Cookie named `__Host-hestia_session` when served over HTTPS (`tailscale serve` recommended). The proxy strips Hestia's session cookie from forwarded `Cookie` headers and drops upstream `Set-Cookie` for it. Wrong bearer keys count against the login rate limit. All proxied apps share one origin and can read each other's cookies/storage — documented; host-based routing (L6) is the fix. Refined 2026-12-04: the `Origin`/`Sec-Fetch-Site` check is mandatory for requests without an `Authorization` header (cookie auth, login); a bearer request may omit `Origin` (a cross-site page can't attach the key), but a present, mismatched one is still 403 | The port split stops proxied apps from *reading* management responses but not from *sending* requests with the cookie attached |
| D27 | **Config edits** (2026-12-04). `GET /api/v1/config` returns the services plus a `revision` (hash of the file) as `ETag`; every write sends `If-Match` (412 if stale, 428 if missing), so concurrent tabs or hand edits are never overwritten. Writes: `PUT /api/v1/config` (whole), `PUT`/`DELETE /api/v1/config/services/{id}` (one service; DELETE relinquishes). No JSON merge-patch: `null` already means something (`health_path`, `idle_timeout_s`). Every service field has an **edit tier**: `tuning` (timeouts, idle, queue, health path/status), `routing` (add/remove a service, `upstream`, `readiness`), `exec` (`driver`, commands, `env`, `ssh_agent`). `HESTIA_CONFIG_EDITS=exec|routing|tuning|off` (default `exec`) allows that tier and the ones below; others get 403 `edit_locked` listing the fields. Independently, D19's busy-service 409 applies to any change of lifecycle fields, to removing a service while an operation or accepted control action runs on it (requests in flight alone don't block removal: they finish on the old instance), and to re-adding an id whose removed instance still serves requests. A control action reserves its instance when accepted, so a restart stops and starts the same instance. The file stays fully editable by hand; writes keep its comments (round-trip YAML) | Partial edits without merge-patch ambiguity; harmless tuning stays editable while code execution can be locked to the file |

### Dropped from legacy (don't port)

SQLAlchemy models + `hestia.db` (never read or written), strategy plugin loader
and load balancer/model router, `/api/v1/requests` JSON envelope dispatcher,
the 724-line custom logger, `BaseHTTPMiddleware` request logging, the implicit
`ollama` default and unknown-id→ollama fallback, the `<SVC>_<FIELD>` env-suffix
config parser, retries/fallback URL (can't replay a streamed body; revisit only
with a real need), the Semaphore client and the custom task-runner API (D7).

## Phases

### Phase 1 — Registry + streaming proxy ✅
Done; items P1.1–P1.9 in the tracker (P1.9, a live streamed generate, still open).

### Phase 2 — Lifecycle, `command` driver, idle shutdown
- `ServiceLifecycle` owner per Service instance (D19): states `cold`, `starting`,
  `ready`, `stopping`, `failed`, `unknown` + `asyncio.Lock`; request leases (D17);
  one result per operation (D21); ready only after readiness passes within
  `start_timeout_s` (D9, D22); failure wakes every waiter with an error
  (→ 503 `start_failed`, then `start_cooldown` while backing off, D24).
- `unknown` is left only by a fresh observation; no start/stop is issued from it
  without one (D18).
- Single-flight wake: concurrent requests to a cold Service trigger one start.
- Bounded wait queue per Service (`max_waiting`) → 503 `queue_full`.
- Drivers behind one small interface (`start()`, `stop()`, optional `is_running()`):
  - `none` — Hestia never starts/stops it; state from probes only.
  - `command` — `start`, `stop`, optional `status` argv lists; `command_timeout_s`;
    `env:` passthrough, `ssh_agent` opt-in (D10–D13, D16). Runs via
    `asyncio.create_subprocess_exec` under the rules in D20.
- Idle monitor: one asyncio task, checks `activity.idle_for()` against
  `idle_timeout_s`; never stops while in flight; a request arriving during
  `stopping` waits, then wakes again.
- Startup reconciliation: on boot, observe each Service concurrently without
  blocking app startup; running services are adopted (D24); undecidable → `unknown`.
- Tests with real tiny scripts as commands (no mocks of subprocess): success,
  non-zero exit, timeout + process-group kill, missing executable, concurrent
  wake, both sides of the lease/stop race, request during stop, idle stop skipped
  while streaming, unconfirmed stop → `unknown`, `tcp` readiness. Real-socket
  (uvicorn) tests for a cold POST with a streamed body and a client disconnecting
  while waiting.

Example:
```yaml
comfyui:
  upstream: http://gpu-box:8188
  health_path: /system_stats
  driver: command
  start: [ssh, gpu-box, systemctl, --user, start, comfyui]
  stop:  [ssh, gpu-box, systemctl, --user, stop, comfyui]
  idle_timeout_s: 900
```

### Phase 3 — Control API + auth
- Separate listeners: proxy (`/services`, `/health`) and management (`/api`,
  dashboard) on `HESTIA_ADMIN_PORT` (D3, D16).
- `POST /api/v1/services/{id}/start|stop|restart` (driver services only; stop
  drains unless `force=true`, D24); returns the operation's final result.
- `GET/PUT /api/v1/config`, `PUT/DELETE /api/v1/config/services/{id}` (D27):
  `If-Match` revision → validate → atomic write (temp file + rename in the config
  directory) → hot-swap Registry under D19; edit tiers via `HESTIA_CONFIG_EDITS`;
  bounded config change history.
- API key (`HESTIA_API_KEY`) required on management routes (bearer header or
  session cookie; `hestia serve` refuses to start without one, 2026-12-05); origin checks on every mutating request (D26). Proxy stays open.
- Structured access log as pure ASGI middleware; basic metrics as JSON (`GET /api/v1/metrics`).
- API contract (D15): declared response + error models, stable `operationId`s,
  `openapi.json` exported by a `just` recipe and checked in CI.
- `GET /api/v1/events` (SSE) per D23: snapshot on connect, typed deltas, heartbeat.

### Phase 4 — Dashboard
- `packages/frontend`: React + react-router + TanStack Query + Tailwind; builds
  into the backend package, served on the management port; Vite proxies `/api` in dev.
  API types generated from `openapi.json`; live updates from the SSE stream.
- Service list with state, in-flight, idle time, last error and recent start/stop
  history (from what the backend already tracks — no separate audit log); start/stop; config editor.
- `packages/e2e`: Playwright against a fake upstream and script-based `command` drivers.

### Phase 5 — Websockets
- Websocket proxy on the same route; open sockets count as in flight.
- Route a ComfyUI client through Hestia; verify long cold start tolerance.

### Later (not scheduled)
- `docker` driver: Docker Engine API over unix socket / TCP via `httpx`; exact running state.
- `http` driver: configured request for start/stop; auth headers from env.
- `process` driver: Hestia owns a local child process (llama-swap style).
- Machine power: wake-on-LAN, suspend/shutdown.
- "Keep off" hold: a manually stopped service doesn't wake on requests until resumed.
- Host-based routing (`<id>.hestia`) for browser apps that can't live under a sub-path.

### Deployment (alongside phase 2/3)
- Single Dockerfile (frontend build stage → uv runtime), slim but with
  `openssh-client` (the main `command` use is SSH); `-ansible` variant adds
  `ansible-core`. Compose with Tailscale sidecar, config *directory* mounted
  writable (atomic replace needs it), SSH key + `known_hosts` mounted read-only
  (`BatchMode=yes`, pinned host keys); healthcheck on `/health`.
- Bare-metal installs: docs say bind to the tailnet address, not `0.0.0.0`;
  recommend a restricted remote user / `authorized_keys` `command=` for SSH.

## Status log

- **2026-11-09** — Legacy moved to `../Hestia-legacy`. Phase 1 implemented:
  24 tests green, ruff clean; real Ollama GET + POST through the proxy verified.
  Upstream request framing checked over real sockets (fixed body → Content-Length
  only; streamed body → chunked only). Published as public
  `mNandhu/Hestia` (AGPL-3.0-or-later); legacy renamed `Hestia-Legacy-v2` (private). CI green.
- **2026-12-04** — Driver model revised: Semaphore dropped; `command` driver
  (SSH/systemd/docker/tmux/Ansible) in phase 2, `docker`/`http` later (D7, D9–D14).
  Hestia framed as a generic gateway; Ollama/ComfyUI are test references.
  API contract + SSE added to phase 3 (D15).
- **2026-12-04** — Adversarial review (Codex) of 994643a. Accepted: separate
  management port + command edits as an explicit trust boundary (D16), request
  leases (D17), tri-state observation (D18), instance ownership on hot-swap (D19),
  command runner limits (D20), waiter semantics (D21), readiness modes (D22), SSE
  contract (D23), owner policy (D24), sub-path scope (D25). Auth model written up
  as D26 (cookies ignore ports → origin checks on mutations). Found and fixed B1
  (shared upstream cookie jar leaked sessions between callers).
- 2026-12-04: Phase 2 implemented (all but the live check P2.19): `command` driver and runner, tri-state observation and readiness, `ServiceLifecycle` with leases, wiring, idle monitor, boot reconciliation, views. Built by parallel agents (Opus, Sonnet, GPT) behind fixed contracts; every part cross-reviewed by a different model; 13 review findings fixed with regression tests. 182 tests.
- 2026-12-04: P2.19 live check passed against a throwaway `traefik/whoami` container on a shared VM. Over ssh: boot reconcile via `status` → cold; cold request 200 in ~4 s; 5 concurrent cold requests → one start; idle stop after 30 s confirmed via `status`. Via `ansible-playbook` (`examples/ansible/docker-container.yml`): cold request 200 in ~8 s, idle stop confirmed. Findings: (1) on that host a stopped container's port *times out* (firewall drop) rather than refusing, so only a `status` command could confirm stops — D18 working as intended; (2) a filter on that network drops HTTP requests carrying `X-Forwarded-For: 127.0.0.1`, so live checks must reach Hestia through a non-loopback address.
