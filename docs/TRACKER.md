# Hestia tracker

Status of every piece of work in the redesign. Reasoning, decisions (D1–D26) and
the per-phase design live in `redesign-plan.md`; terms in `../CONTEXT.md`.

Legend: `[ ]` open, `[x]` done (commit hash), `[-]` dropped (reason). Phase 1 shipped
as the initial commit, so its items say that instead of a hash.
IDs: `H` housekeeping, `P<phase>.<n>` phase work, `L` later (unscheduled), `X` deployment,
`B` bugs found later, `Q` open questions. **Update the line in the same commit as the work.** Don't make a separate commit
just to record a hash; fold tracker updates into the next substantive commit.
New items get the next free ID; never reuse one.

## Housekeeping

- [x] **H1** Move legacy repo to `../Hestia-legacy`; new repo at `~/Projects/Hestia`
- [x] **H2** First commit of phase 1; `hestia.yml` stays ignored (initial commit)
- [x] **H3** Legacy GitHub repo renamed `mNandhu/Hestia` → `mNandhu/Hestia-Legacy-v2` and made private (2026-11-09; 0 stars/forks lost). Local `../Hestia-legacy` remote updated. The name `Hestia-Legacy` was already taken by the older Jun–Aug 2025 generation (private, untouched)
- [x] **H6** New public `mNandhu/Hestia` created and pushed; AGPL-3.0-or-later (initial commit)
- [x] **H4** CI green on GitHub (initial commit)
- [ ] **H5** Pre-commit hook (ruff check + format on staged `.py`)

## Phase 1 — Registry + streaming proxy

- [x] **P1.1** `hestia.yml` registry: strict validation (`extra=forbid`, id pattern), no secrets (`services/registry.py`) (initial commit)
- [x] **P1.2** `/services/<id>/<path>` streaming proxy: no buffering either way, hop-by-hop stripping, `X-Forwarded-*`, repeated headers kept (`services/proxy_stream.py`) (initial commit)
- [x] **P1.3** Error mapping 404 `unknown_service` / 502 `upstream_unreachable` / 504 `upstream_timeout`; mid-stream failure aborts the connection (initial commit)
- [x] **P1.4** In-flight tracking, released on success, upstream error and client disconnect (`services/activity.py`) (initial commit)
- [x] **P1.5** `GET /api/v1/services`, `/{id}`, `/{id}/health`; root `/health` (initial commit)
- [x] **P1.6** `hestia serve | check` CLI, `justfile`, CI workflow, `CONTEXT.md`, `CLAUDE.md` (initial commit)
- [x] **P1.7** Tests (24): registry, proxy via ASGI, real-uvicorn streaming + disconnect, two real hops for request framing (initial commit)
- [x] **P1.8** Live check vs real Ollama: GET `/api/tags` 200, POST `/api/show` 200 (initial commit)
- [ ] **P1.9** Live check: streamed POST `/api/generate` through Hestia, tokens arrive incrementally (loads a model; do by hand)

## Phase 2 — Lifecycle, `command` driver, idle shutdown

- [x] **P2.1** Registry fields: `driver` (`none` | `command`), `idle_timeout_s`, `start_timeout_s`, `max_waiting`, driver options; reject driver options on `none`; `health_path: null` allowed (D14) (70fe55a)
- [x] **P2.2** `ServiceLifecycle` per Service instance: states `cold → starting → ready → stopping → cold` + `failed`, `unknown`; one `asyncio.Lock`; one result per operation (D19, D21) (9c41f89)
- [x] **P2.3** Single-flight wake: concurrent requests to a cold Service trigger exactly one start (9c41f89)
- [x] **P2.4** Ready only after readiness passes within `start_timeout_s` (D22); failure wakes every waiter → 503 `start_failed` (9c41f89)
- [x] **P2.5** Bounded wait per Service (`max_waiting`) → 503 `queue_full`; total wait bounded by `start_timeout_s`; slot freed on success/failure/timeout/disconnect without reading the body (D21) (9c41f89)
- [x] **P2.6** Driver interface (`start`, `stop`, optional `is_running`) + `none` driver (probe only; Hestia never starts/stops it) (70fe55a)
- [-] **P2.7** ~~`semaphore` driver~~ — dropped 2026-12-04 (D7): replaced by P2.14
- [x] **P2.8** Idle monitor: one asyncio task; stop when `idle_for() > idle_timeout_s` and `in_flight == 0`; driver services only (1255bdb)
- [x] **P2.9** Request arriving during `stopping` waits for stop, then wakes again (9c41f89)
- [x] **P2.10** Startup reconciliation: observe every Service concurrently on boot without blocking startup; adopt running ones; undecidable → `unknown` (D24) (1255bdb)
- [x] **P2.11** Service views: lifecycle state, last observation, readiness mode (incl. *assumed*), last operation error kind/exit code; output tail only on authenticated views (D16, D18) (1255bdb)
- [-] **P2.12** ~~Fake Semaphore tests~~ — dropped 2026-12-04 (D7): replaced by P2.18
- [-] **P2.13** ~~Live check via real Semaphore~~ — dropped 2026-12-04 (D7): replaced by P2.19
- [x] **P2.14** `command` driver: `start`/`stop`/optional `status` argv lists, no shell, `command_timeout_s`, exit 0 = success; runner per D20 (process group, TERM→KILL, stdin null, cwd, 16 KiB output tail, typed errors) (70fe55a)
- [x] **P2.15** Stop confirmation: after stop exits 0, observe `stopped` within a short window; else `unknown` (D11, D18) (9c41f89)
- [x] **P2.16** Child env: minimal base (`PATH`, `HOME`, `LANG`) + per-service `env:` passthrough names (unknown name = config error); `SSH_AUTH_SOCK` only with `ssh_agent: true`; never Hestia's own secrets (D12, D16) (70fe55a)
- [x] **P2.17** Missing executable: detected at load and in `hestia check`; service shows `executable_not_found` + install hint (ansible-playbook, ssh, docker, …); other services unaffected (D13) (70fe55a)
- [x] **P2.18** Tests with real tiny scripts as commands: success, non-zero exit, timeout + group kill, missing executable, concurrent wake, both sides of the lease/stop race, request during stop, idle stop skipped while streaming, unconfirmed stop → `unknown`, `tcp` readiness; real-socket cold POST with streamed body and disconnect while waiting (1255bdb)
- [x] **P2.19** Live check: a homelab service via `command` over SSH (systemd or docker) — cold start on request, stop after idle; plus one via `ansible-playbook` — done 2026-12-04 against a throwaway Docker container on a shared VM (ssh and `examples/ansible/docker-container.yml`) (6041cef)
- [x] **P2.20** Request leases: admission and stop claim decided atomically under the service lock; lease released exactly once incl. cancellation before the response starts (D17) (1255bdb)
- [x] **P2.21** Observation: tri-state `running`/`stopped`/`unknown` for HTTP probe and `status` (`stopped_exit_codes`, default `[3]`); `health_ok_status`; no start/stop from `unknown` without a fresh observation (D18) (9c41f89)
- [x] **P2.22** Readiness modes `http` / `tcp` / `command` / `none` (D22); `/health` view when probing is off (9c41f89)
- [x] **P2.23** Global command concurrency cap (default 4) with a slot reserved for stops (D20) (70fe55a)
- [x] **P2.24** Failed-start backoff: exponential cooldown → 503 `start_cooldown` (D24) (9c41f89)

## Phase 3 — Control API + auth

- [x] **P3.1** `POST /api/v1/services/{id}/start | stop | restart` (driver services only; 409 for `none`); stop drains unless `force=true`; `restart` = drained stop then start, one result; returns the operation's final result (D23, D24) (2ffa389)
- [x] **P3.2** `HESTIA_API_KEY` required on management routes: bearer header or signed session cookie (`POST`/`DELETE /api/v1/session`, rate-limited login); JSON content-type on every mutating request, origin check unless bearer-authenticated; `__Host-` cookie over HTTPS; proxy stays open on the tailnet (D3, D16, D26) (2ffa389)
- [x] **P3.3** `GET /api/v1/config` (no secrets in output) (2ffa389)
- [x] **P3.4** `PUT /api/v1/config` and `PUT`/`DELETE /api/v1/config/services/{id}`: `If-Match` revision (412/428) → validate → atomic write keeping comments (temp + rename in config dir) → hot-swap under D19 (409 for lifecycle changes on a busy service, for removing one with an operation or control action running, and for re-adding an id still serving requests on its removed instance; removed services relinquished); edit tiers `HESTIA_CONFIG_EDITS=exec|routing|tuning|off` → 403 `edit_locked` (D4, D5, D16, D27) (2ffa389)
- [x] **P3.5** Access log as pure ASGI middleware (never `BaseHTTPMiddleware`) (2ffa389)
- [x] **P3.6** Basic metrics as JSON (`GET /api/v1/metrics`): requests, errors by kind, wake count and duration per Service (2ffa389)
- [x] **P3.7** API contract: declared response + error models, stable `operationId`s; `openapi.json` exported by a `just` recipe, CI fails if stale (D15) (2ffa389)
- [x] **P3.8** `GET /api/v1/events` SSE: snapshot on every connect, typed versioned deltas with `seq`, heartbeat, slow-consumer close, cookie or header auth (D23) (2ffa389)
- [x] **P3.9** Separate listeners: proxy port and management port (`HESTIA_ADMIN_PORT`) (D3, D16) (2ffa389)
- [x] **P3.10** Bounded history: config changes and recent operations per service (in memory, last 50) (D16, D23) (2ffa389)
- [x] **P3.11** Tests: config auth, cross-origin/form POST rejected, session expiry and key rotation, login rate limit, edit tiers, stale revision 412, hot-swap of a busy service, SSE reconnect gets a fresh snapshot (2ffa389)

Phase 3 landed as one commit (2ffa389).
Reviews: each part by a model from the other provider (A Opus → GPT-6.2 Sol,
B GPT → Opus, C Sonnet → GPT, D GPT → Sonnet); every finding fixed with a
regression test before the squash.

## Phase 4 — Dashboard

- [x] **P4.1** pnpm workspace; `packages/frontend` (React, react-router, TanStack Query, Tailwind); builds into the backend package; Vite proxies `/api` in dev; API types generated from `openapi.json`. Build lands in `src/hestia/web/` (gitignored); CI job `frontend` checks types, lint and build (7e0d3da)
- [x] **P4.2** Serve the built UI on the management port, mounted after the API routes. `uv build` includes the gitignored `web/` in the wheel when the frontend is built first. The image build is tracked in X1. (7e0d3da)
- [x] **P4.3** Services page: state, in-flight, idle time, health, last error, recent start/stop history (live via SSE); start/stop/restart (7e0d3da)
- [x] **P4.4** Config editor (validates server-side, shows errors per service) (7e0d3da)
- [x] **P4.5** Login/logout: API key entry exchanged for the session cookie; key never stored in JS; all mutations sent as JSON (D26) (7e0d3da)
- [x] **P4.6** `packages/e2e`: Playwright against a fake upstream + script-based `command` drivers; CI job (7e0d3da)

## Phase 5 — Websockets

- [ ] **P5.1** Websocket proxy on `/services/<id>/...`; open sockets count as in flight
- [ ] **P5.2** Route a ComfyUI client through Hestia; verify long cold start + header passthrough

## Later (unscheduled)

- [ ] **L1** `docker` driver: Docker Engine API over unix socket / TCP via `httpx`; exact running state
- [ ] **L2** `http` driver: configured request for start/stop; auth headers from env
- [ ] **L3** `process` driver: Hestia owns a local child process (llama-swap style)
- [ ] **L4** Machine power: wake-on-LAN, suspend/shutdown
- [ ] **L5** "Keep off" hold: a manually stopped service doesn't wake until resumed (D24)
- [ ] **L6** Host-based routing (`<id>.hestia`) for browser apps that can't live under a sub-path (D25)

## Deployment

- [ ] **X1** Dockerfile: frontend build stage → uv runtime, slim + `openssh-client`; healthcheck on `/health`
- [ ] **X2** Compose with Tailscale sidecar (legacy `docker-compose-tailscale.yml` pattern); config directory mounted writable; SSH key + `known_hosts` read-only, `BatchMode=yes`
- [ ] **X3** Deploy on the tailnet (`hestia:8080`); route Ollama through it (ComfyUI after P5.2)
- [ ] **X5** Docs: HTTPS via `tailscale serve` (uvicorn trusts `X-Forwarded-Proto`/`-For` only from `FORWARDED_ALLOW_IPS`, default 127.0.0.1: right when `tailscale serve` runs on the same host; covered by `test_auth_live.py`); proxied apps share one origin (cookies/storage); bare-metal bind to the tailnet address; restricted SSH user / `authorized_keys` `command=`; remote-shell quoting with `ssh`
- [ ] **X4** `-ansible` image variant (adds `ansible-core`) (D13)

## Bugs found later

- [x] **B1** Shared upstream client kept a cookie jar: one caller's upstream `Set-Cookie` was replayed on other callers' requests (session leak). Jar now rejects all cookies; cookies pass through as headers only. Regression test in `test_proxy_integration.py` (64ffc50)

## Open questions

- [x] **Q1** Repo naming: legacy → `Hestia-Legacy-v2` (private); rebuild takes `Hestia` (see H3, H6)
- [x] **Q2** Proxy prefix stays `/services/<id>`; no bare `/<id>`. Apps that can't live under a sub-path get host-based routing later (L6, D25)
- [x] **Q3** Drivers: `none` + `command` in phase 2; `docker`, `http`, `process`, machine power later (L1–L4). Semaphore dropped (D7, 2026-12-04)
