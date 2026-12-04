# Hestia redesign plan

- **Date started:** 2026-11-09
- **Status:** Phase 1 done (initial commit); Phase 2 next (driver model revised 2026-12-04)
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

Comparable tools: Sablier (scale-to-zero for containers behind Traefik/Caddy),
llama-swap (on-demand llama.cpp processes). Both are tied to one runtime; Hestia's
niche is any service, any host, any start mechanism, behind one small proxy.

## Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Rebuild in a new repo; legacy kept as archive | Little worth keeping; structure was the problem |
| D2 | Monorepo: `packages/backend` (FastAPI, uv), later `packages/frontend`, `packages/e2e` | Frontend and e2e slot in without restructuring |
| D3 | Proxy open on the tailnet; control/config API needs an API key | Tailnet is the perimeter; protect mutations |
| D4 | `hestia.yml` is the source of truth; the dashboard edits it atomically | Git-friendly, readable |
| D5 | Secrets only from env; never written to YAML | Legacy PUT /config leaked env secrets into YAML |
| D6 | Websocket proxy deferred to phase 5 | Not needed for current use |
| D7 | Per-service **driver**. Phase 2: `none`, `command`. Later: `docker`, `http`, maybe `process`. **No Semaphore driver** (revised 2026-12-04) | Hestia stays standalone; `command` covers SSH, systemd, docker CLI, tmux and Ansible (`ansible-playbook`) without a server in between; `http` will cover Semaphore/Proxmox/HA if anyone wants them |
| D8 | Idle = no requests **in flight** for `idle_timeout_s` | Never stop a service mid-stream |
| D9 | A driver only *initiates* start/stop. Readiness is decided by Hestia's health probe, the same for every driver | Keeps drivers tiny and swappable; no per-driver "is it done?" polling |
| D10 | `command` runs an argv list (no shell), with a timeout; exit 0 = success. Start must return (launch in background), never run the server in the foreground. Commands should be idempotent | Predictable, no quoting/injection surprises; `[sh, -c, "..."]` is the explicit opt-in to a shell |
| D11 | Stopped = stop command exited 0, then a short check that the service is really down (health probe fails, or `status` command says not running) | Exit code alone can lie; probing alone is slow |
| D12 | Child processes get a minimal env (`PATH`, `HOME`, `LANG`, `SSH_AUTH_SOCK`) plus the vars the service lists in `env:`. No `${VAR}` interpolation into argv | Secrets stay in env, never in YAML or on the command line (`ps`); Hestia's own secrets (`HESTIA_API_KEY`) never leak to children |
| D13 | Missing executables are a per-service problem, not a startup crash: `hestia check` and the service view report `executable_not_found` with an install hint (e.g. `ansible-playbook` → `uv tool install ansible-core`). Base image stays slim; an `-ansible` image variant is offered | Light by default; tools like Ansible are the user's choice, and failure should say how to fix it |
| D14 | Health check is optional: `health_path: null` disables probing. Then ready = start command exited 0 (plus `status`, if given); stopped = stop exited 0 (plus `status`). Optional `status` command (exit 0 = running) for things a probe can't see, e.g. tmux | Some services have no health endpoint; tmux has no other way to report state |
| D15 | API is the product surface for the future dashboard: response/error models declared in FastAPI, stable `operationId`s, OpenAPI schema exported for generated TypeScript types; live state over SSE (`GET /api/v1/events`) | Frontend gets typed client for free and doesn't poll |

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
- `ServiceLifecycle` owner per Service: state machine + `asyncio.Lock`; waiters
  block on an Event; ready only after readiness passes within `start_timeout_s`
  (D9, D14); failure wakes every waiter with an error (→ 503 `start_failed`).
- Single-flight wake: concurrent requests to a cold Service trigger one start.
- Bounded wait queue per Service (`max_waiting`) → 503 `queue_full`.
- Drivers behind one small interface (`start()`, `stop()`, optional `is_running()`):
  - `none` — Hestia never starts/stops it; state from probes only.
  - `command` — `start`, `stop`, optional `status` argv lists; `command_timeout_s`;
    `env:` passthrough (D10–D13). Runs via `asyncio.create_subprocess_exec`;
    stdout/stderr captured (tail kept as the service's last error).
- Idle monitor: one asyncio task, checks `activity.idle_for()` against
  `idle_timeout_s`; never stops while in flight; a request arriving during
  `stopping` waits, then wakes again.
- Startup reconciliation: on boot, probe (or run `status`) for each Service to set initial state.
- Tests with real tiny scripts as commands (no mocks of subprocess): success,
  non-zero exit, timeout, missing executable, concurrent wake, request during
  stop, idle stop skipped while streaming, no-health-check mode.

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
- `POST /api/v1/services/{id}/start|stop|restart` (driver services only).
- `GET/PUT /api/v1/config`: validate → atomic write → hot-swap Registry.
- API key (`HESTIA_API_KEY`) required on control/config routes; proxy stays open.
- Structured access log as pure ASGI middleware; basic metrics.
- API contract (D15): declared response + error models, stable `operationId`s,
  `openapi.json` exported by a `just` recipe and checked in CI.
- `GET /api/v1/events` (SSE): lifecycle transitions, wake/stop results, in-flight changes.

### Phase 4 — Dashboard
- `packages/frontend`: React + react-router + TanStack Query + Tailwind; builds
  into the backend package, served on the same port; Vite proxies `/api` in dev.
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

### Deployment (alongside phase 2/3)
- Single Dockerfile (frontend build stage → uv runtime), slim; `-ansible` variant
  adds `ansible-core` + `openssh-client`. Compose with Tailscale sidecar,
  `hestia.yml` mounted, SSH key mounted read-only; healthcheck on `/health`.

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
