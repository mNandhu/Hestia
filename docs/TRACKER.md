# Hestia tracker

Status of every piece of work in the redesign. Reasoning, decisions (D1–D27) and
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
- [x] **H5** Pre-commit hook (ruff check + format on staged backend `.py`, judged as staged): `.githooks/pre-commit`, turned on with `just hooks` ("Serve field defaults from the config API; add a pre-commit hook")
- [x] **H7** Audit 2026-12-06 (`docs/reviews/2026-12-06-audit.md`). Bugs are B2–B18. Hardening:
  - docs assets vendored with a nonce CSP (PR-1);
  - config staging off the event loop (PR-2);
  - narrower probe errors and distinct error kinds (PR-3, PR-4);
  - auth, login and SSE logic moved out of `api/` (PR-6, PR-7, PR-8);
  - one body check (PR-9);
  - the control margin derived from the kill grace (PR-10);
  - precise types and declared deps (PR-11, PR-12);
  - test synchronisation and the e2e harness/locator fixes (WK-3–6, WK-8–12);
  - stale code removed (ST-1–8, ST-10, ST-11, ST-13);
  - docs brought in line (DOC-1–13).

  (bd6a61f, 2f2e292)
- [x] **H8** Audit leftovers, each small and independent:
  - a bounded worker pool for config `_off_loop` (`services/config_io.py`, `ConfigWorkers` on the management app's state) ("Pin the config directory for writes and report directory sync failures");
  - a startup sweep of stale `.hestia.yml.*.tmp` files (`sweep_temp_files`, in the lifespan) ("Pin the config directory for writes and report directory sync failures");
  - keep aliases to surviving inherited nodes when flattening a parent (unchanged anchored nodes) ("Pin the config directory for writes and report directory sync failures");
  - report a directory fsync failure as its own outcome: writes return `ConfigWriteView` with `synced`, and the Config page's toast says so ("Pin the config directory for writes and report directory sync failures");
  - the control route may answer `202 pending` more often since start clipping: a start that ran out of time is settled by one more look (up to a `status` command's timeout plus a probe), which the bound didn't cover. `control_bound_s` now adds `ServiceHealth.assess_budget_s()` to a start and to a failed stop's settling look ("Settle the lifecycle and runtime leftovers of the architecture review");
  - rename the internal tone `always` (ST-12, needs prototype CSS) to `unmanaged`, in code, `ui.css` and the prototype ("Close the dashboard leftovers: history gap, tone rename, export lint, e2e");
  - remove test-only public members (ST-8 rest): `ServiceLifecycle.relinquished`, `ReportChannel.open`, `EventBus.subscriber_count` and `CommandDriver.env` are gone; tests check behaviour or read private state through a named helper ("Settle the lifecycle and runtime leftovers of the architecture review"); `ConfigDiff.empty` too ("Pin the config directory for writes and report directory sync failures");
  - a marker StreamHandler instead of the `type: ignore` in `core/logging_setup.py` ("Trust forwarding headers only from declared proxies");
  - re-enable `react/only-export-components` ("Close the dashboard leftovers: history gap, tone rename, export lint, e2e");
  - docs-asset nits (`sourceMappingURL`, LICENSE content type, `nosniff` on `/_docs`) ("Trust forwarding headers only from declared proxies");
  - e2e tests: a session 500 on refetch keeps the app up, no stale toast after sign-out then sign-in, Config "Remove service" ("Close the dashboard leftovers: history gap, tone rename, export lint, e2e").
- [x] **H9** Architecture review: the candidates in `docs/reviews/2026-12-06-audit.md`. Folds in PR-5, PR-13, WK-1, WK-2, WK-7 and ST-9.
  - [x] Candidate 1: `InstanceSet` (`services/instance_set.py`) owns the Service instances; one synchronous `reconfigure(registry, commit)` does the busy check, builds, renames (disk and revision checks inside `commit`, after building; 412 still before 409) and swaps. (fb051f7)
  - [x] Candidate 2: `ServiceView` carries `start_timeout_s`, `max_waiting` and `state_age_s`; operation records are `start | stop`. Closes PR-13 and the dashboard half of WK-2 (`DEFAULTS`, `setting()`). `EVENTS_VERSION` stays 1 (fields only added). (f045aee)
  - [x] Candidate 3 (strong half): 422 `invalid_config` adds structured `issues`; the Config draft policy is `components/configDraft.ts` with a Vitest suite; `serviceIssues` deleted. Closes WK-1. ("Move the config draft into a module and return structured 422 issues")
  - [x] Candidate 7: `health_probe.py` folded away (the `/health` route maps `observe_endpoint` directly); `hestia check` and `build_instance` share `command_problems`. Closes ST-9. (d6f051d)
  - [x] Candidate 5: `lib/history.ts` is the dashboard's one history core (merge, dedupe, `capped`, stream cache in completion order, strip cells) with `lib/history.test.ts`; one 50-op cap. ("Deepen the dashboard's Service history into one module")
  - [x] Candidate 6: the instance holds the one current definition; the driver, health check and lifecycle read it through a getter, so leaf rebinds are gone. ("Keep one current Service definition per instance")
  - [x] Candidate 4: each instance has one report channel, cut at `relinquish`; the lifecycle authors every operation record; `OperationErrorKind` drops `state_unknown`, `reconfigured` and `no_driver`. Control responses carry an `action_id`; every action ends with an SSE `action.finished` (outcome, error or refusal; not history or metrics) published by the runtime after the action's records, so a 202's end survives a restart's between-phases gap, a following action and the service's removal. Closes PR-5 and most of WK-7. ("Give each instance one report channel and let the lifecycle own records")
  - [x] Candidate 4 leftovers (GPT P3s, all reproduced): (a) a queued `service.updated` can render the replacement before `config.changed` (pre-existing; tag lifecycle updates with instance identity); (b) a same-id swap between an idle stop's finish and its deferred report loses the record (pre-existing); (c) re-applying the same `Registry` object mid-assessment can mix definitions in the health check (only via `InstanceSet.reconfigure` directly; use a per-binding generation). Fixed with one token: `ServiceInstance.binding`, fresh per instance and per `rebind`. (a) lifecycle `service.updated` events carry it and `delta_frame` drops one whose binding is no longer current; (c) `ServiceHealth` compares it instead of the `Service` object; (b) `relinquish` delivers records not yet sent (`flush_records`) before the cut, ahead of the swap's `forget` ("Settle the lifecycle and runtime leftovers of the architecture review")
  - [x] Candidate 5 leftover (pre-existing, GPT P2): after a reconnect that missed more ops than the snapshot holds, stale REST data plus the new snapshot read as `capped: false`, so the strip draws one state across the gap. Fixed in `mergeHistory`: a full snapshot's worth of stream ops sharing nothing with the REST copy, and newer than it, drops the stale REST side and reads as capped ("Close the dashboard leftovers: history gap, tone rename, export lint, e2e").
  - [x] Server-side field facts (candidate 3): `GET /api/v1/config` sends `defaults` (`registry.field_defaults`), and the `fallback`s in `components/configModel.ts` are gone. Closes WK-2. ("Serve field defaults from the config API; add a pre-commit hook")
  - [x] Review leftovers: DELETE `/config/services/{id}` reuses the PUT 422 description (its own now) ("Pin the config directory for writes and report directory sync failures"); e2e for 422 field focus, picker badges on another service and clearing on switch ("Close the dashboard leftovers: history gap, tone rename, export lint, e2e").
    - [x] Backend part: a reconciliation that can't be scheduled is logged and the rest of `reconfigure` (other instances, `forget`) still runs; `Runtime.open` runs inside the lifespan's `try`, so a failed build still runs `aclose`; `Runtime` keeps attribute overrides for tests (`drain_wait_s`, `control_margin_s`, `control_bound_s`), now documented on the class ("Settle the lifecycle and runtime leftovers of the architecture review")

## Phase 1 — Registry + streaming proxy

- [x] **P1.1** `hestia.yml` registry: strict validation (`extra=forbid`, id pattern), no secrets (`services/registry.py`) (initial commit)
- [x] **P1.2** `/services/<id>/<path>` streaming proxy: no buffering either way, hop-by-hop stripping, `X-Forwarded-*`, repeated headers kept (`services/proxy_stream.py`) (initial commit)
- [x] **P1.3** Error mapping 404 `unknown_service` / 502 `upstream_unreachable` / 504 `upstream_timeout`; mid-stream failure aborts the connection (initial commit)
- [x] **P1.4** In-flight tracking, released on success, upstream error and client disconnect (`services/activity.py`) (initial commit)
- [x] **P1.5** `GET /api/v1/services`, `/{id}`, `/{id}/health`; root `/health` (initial commit)
- [x] **P1.6** `hestia serve | check` CLI, `justfile`, CI workflow, `CONTEXT.md`, `CLAUDE.md` (initial commit)
- [x] **P1.7** Tests (24): registry, proxy via ASGI, real-uvicorn streaming + disconnect, two real hops for request framing (initial commit)
- [x] **P1.8** Live check vs real Ollama: GET `/api/tags` 200, POST `/api/show` 200 (initial commit)
- [x] **P1.9** Live check: streamed POST `/api/generate` through Hestia, tokens arrive incrementally (loads a model; do by hand). 2026-12-07, local Ollama `llama3.2:1b` behind `hestia serve`: 200 chunked `application/x-ndjson`, 84 lines each read at its own time, first at 0.04 s, last at 2.8 s; access log `outcome=finished`

## Phase 2 — Lifecycle, `command` driver, idle shutdown

- [x] **P2.1** Registry fields: `driver` (`none` | `command`), `idle_timeout_s`, `start_timeout_s`, `max_waiting`, driver options; reject driver options on `none`; `health_path: null` allowed (D14) (70fe55a)
- [x] **P2.2** `ServiceLifecycle` per Service instance: states `cold → starting → ready → stopping → cold` + `failed`, `unknown`; one `asyncio.Lock`; one result per operation (D19, D21) (9c41f89)
- [x] **P2.3** Single-flight wake: concurrent requests to a cold Service trigger exactly one start (9c41f89)
- [x] **P2.4** Ready only after readiness passes within `start_timeout_s` (D22); failure wakes every waiter → 503 `start_failed` (9c41f89)
- [x] **P2.5** Bounded wait per Service (`max_waiting`) → 503 `queue_full`; total wait bounded by `start_timeout_s`; slot freed on success/failure/timeout/disconnect without reading the body (D21) (9c41f89)
- [x] **P2.6** Driver interface (`start`, `stop`, optional `status`) + `none` driver (probe only; Hestia never starts/stops it) (70fe55a)
- [-] **P2.7** ~~`semaphore` driver~~ — dropped 2026-12-04 (D7): replaced by P2.14
- [x] **P2.8** Idle monitor: one asyncio task; stop when `idle_for() > idle_timeout_s` and `in_flight == 0`; driver services only (1255bdb)
- [x] **P2.9** Request arriving during `stopping` waits for stop, then wakes again (9c41f89)
- [x] **P2.10** Startup reconciliation: observe every Service concurrently on boot without blocking startup; adopt running ones; undecidable → `unknown` (D24) (1255bdb)
- [x] **P2.11** Service views: lifecycle state, last observation, readiness mode (incl. *assumed*), last operation error kind/exit code; command output tails stay internal, never in views or SSE (D16, D18) (1255bdb)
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

- [x] **P5.1** Websocket proxy on `/services/<id>/...`; open sockets count as in flight. `services/proxy_socket.py` (`ProxySocket`, raw ASGI `WebSocketRoute`s): admission like a request (waits out a cold start, a client leaving frees its slot), upstream via the `websockets` client (no env proxy, HTTP's request headers minus `Sec-WebSocket-*`, subprotocols passed through), HTTP denial responses before accept (admission/upstream errors; the upstream's own refusal relayed), messages relayed both ways, close codes and reasons mapped (drop without close frame → 1014), upstream redirects relayed not followed, a client leaving during the upstream handshake frees the lease, upstream writes bounded by `read_s`. Lease held for the socket's life; shutdown closes sockets with 1012. Access log and metrics cover sockets. D29. `test_websocket_live.py`; SIGTERM with an open socket checked by hand (exit 0 in 0.4 s). Reviewed by GPT-6.2 Sol and Opus; fixes folded in ("Proxy websockets on the service routes")
  - Consequence to watch: an open socket (a ComfyUI browser tab) blocks idle stop, makes a non-forced stop drain until it closes, and gets lifecycle config edits for that service a 409. A per-service socket idle limit is a possible follow-up if that bites
- [x] **P5.3** A manual stop with open sockets: the stop question names them apart; while it waits the dashboard shows "Waiting for sockets to close" with the counts and turns the waiting action's button into "Stop now" / "Restart now" (forced). `ServiceView.open_sockets` / `draining` (the waiting action, so another client's waiting restart is overridden as a restart); `Lease.open_socket` registers a cut callback that a forced stop calls before its stop command (1001 to both sides). Reviewed by Opus; fixes folded in. Backend live tests, unit tests for labels, e2e for the override ("Show waiting stops and let open sockets be cut")
- [x] **P5.4** Tunnels, pinned CAs and the Origin rewrite (D30): `tunnel:` argv supervised per instance (`services/upstream_tunnel.py`, started and ended by the runtime, restart backoff, waits for its local end before a request connects); `tls_ca:` PEM pins an https upstream (own client per instance, websocket `ssl`); `rewrite_origin:` for apps that compare `Origin` with a loopback `Host`. Checked against ComfyUI on compute2 (127.0.0.1:7670, self-signed TLS) through `ssh -N -L`: pinned TLS, ComfyUI's Origin check passes for Hestia's own origin and still 403s a foreign one, HTTP and `/ws`. `tests/test_upstream_tunnel.py`. Reviewed by Opus; fixes folded in (a cancel lost while a run ended, the Config page dropping `env`/`ssh_agent` from a tunnel service, group cleanup, crash orphans, deferred client close, pinned leaf certificates) ("Add tunnels, pinned upstream CAs, the Origin rewrite and a starting-up page")
- [x] **P5.5** "Starting up" page (D31): a browser navigation to a sleeping managed service gets a 503 page with Hestia peeking over the panel (busy, then alarmed on failure), elapsed time against the last start and a pixel progress strip; it wakes the service in the background (`Runtime.wake_soon`) and reloads into the app when ready; a failed start shows kind and exit code and offers "Try again" once the backoff ends. API calls, websockets and scripts keep waiting as before; `wake_page: false` opts out. `api/wake.py`, `src/wake/` (own Vite build `vite.wake.config.ts`), `tests/test_wake_page.py`, `model.test.ts`, `e2e/wake.spec.ts`. Reviewed by Opus; fixes folded in (reload when nothing is waking it, no reload loop on a 404, plain-HTTP navigation check, status polls at debug) ("Add tunnels, pinned upstream CAs, the Origin rewrite and a starting-up page")
- [x] **P5.6** A listener port per service (D32): `port:` (optional, static, `routing` tier, applied live) serves the service at the root of `hestia:<port>` for apps with root-absolute paths (`comfyui-login` redirects and posts to `/login`); `/services/<id>/` keeps working. `api/service_port.py` maps each request onto the proxy route (leases, wake page, websockets, metrics as before; no `X-Forwarded-Prefix`; `/_hestia/status` only for its own service); `cli.PortListeners` binds one uvicorn server per port next to the proxy and follows config writes (`Runtime.registry_changed`), draining a removed port. Ports are unique and never the proxy or dashboard port (registry, config writes, `hestia check`). The dashboard has an "Own port" field and copies that URL. Also: boot reconciliation waits (up to 30 s) for the service's tunnel before it looks, and an HTTP readiness look waits for it within its own timeout; at boot Hestia used to probe a tunnel not up yet and adopt a running ComfyUI as "up but not ready" (failed). Reviewed by Opus; fixes folded in (a service port could take the dashboard's at boot and crash it: `hestia serve` now refuses, and ports open after the dashboard; a port removed and re-added at once stayed closed; the follower could die silently; binding like the proxy for `localhost`/IPv6; refusing a tunnel's local port; the boot tunnel wait only where a look goes through it). `tests/test_service_port.py`, live tests in `test_serve_live.py` ("Serve services on their own ports; tunnel-aware readiness probes")
- [x] **P5.7** Starting-up page redesign: Hestia, turned, winds the service awake at a workbench; the service's name is the loader; a matching failed start; plain wording with the usual start time (median of the last five good starts). `src/wake/scene.ts`, `nameLayout.ts`, `pixel/walker.js`, `pixel/serviceName.js` ("Redraw the starting-up page: Hestia winds the service awake")
- [x] **P5.8** Idle command (D33): `idle_command` + `idle_command_after_s`, run once per idle period before the idle stop; form fields on the Config page ("Add an idle command that runs before the idle stop")
- [x] **P5.9** Config page regrouped by decision instead of edit tier: a summary sentence, one setting per row, durations with units, commands as one quoted line (`argv.ts`), settings that don't apply left out, rarely used ones under Advanced, a sticky header with Save ("Make the Config page readable at a glance")
- [x] **P5.2** Route a ComfyUI client through Hestia; verify long cold start + header passthrough. Live check; needs the ComfyUI host (with or after X3). Check ComfyUI's origin check against the forwarded `Origin` and `Host` (done in P5.4: `rewrite_origin`). P5.6 serves it on its own port for `comfyui-login`. Checked live 2026-12-28: a Moire image through both ComfyUI services with a 118 s cold start; same-origin POST and websocket pass (200, 101), another site's are refused (403) ("Serve field defaults from the config API; add a pre-commit hook")

## Later (unscheduled)

- [x] **L1** `docker` driver: Docker Engine API over unix socket / TCP via `httpx`; exact running state (D36) ("Add docker, process and http drivers and wake-on-LAN")
- [x] **L2** `http` driver: configured request for start/stop; `${NAME}` from env (D37) ("Add docker, process and http drivers and wake-on-LAN")
- [x] **L3** `process` driver: Hestia owns a local child process (llama-swap style) (D36) ("Add docker, process and http drivers and wake-on-LAN")
- [x] **L4** Machine power: wake-on-LAN before the start; suspend/shutdown is the service's stop command (D38). Tested with a fake sender and local sockets, not yet with a real machine ("Add docker, process and http drivers and wake-on-LAN")
- [x] **L8** Allowlist of Hestia's own host names (`HESTIA_PUBLIC_HOSTS`): refuse other `Host` values on the proxy listener (DNS rebinding), which covers `rewrite_origin` too (D35) ("Allowlist the proxy's host names and serve services by name")
- [x] **L7** Show a tunnel's state (up, last error) in the service view and dashboard. `tunnel` in the service view (exit code only, the output stays in the log), an alert and a settings row on the service page, the reason line in the list. Also the idle command's countdown and result (`idle_command`, D33) ("Add keep off, tunnel status and the idle command countdown")
- [ ] **L11** Nodes: a launch that times out, is seen down and comes up after the service was moved runs beside the new copy until a later start or assessment finds it (D40); settle it on the old node instead
- [x] **L13** Choose by command (D43): `choose` picks node and arguments before a start, such as the GPU with the most free memory, automatically or from a list on the starting-up page; pinned or automatic on the service page ("Let a command choose the node and arguments")
- [ ] **L14** Two services that start at the same moment may be given the same GPU by their `choose` commands (D43): run them one at a time and tell each what the others were just given
- [x] **L12** Stop a service while it is starting (D42): from the dashboard, `POST .../stop` or "Cancel start" on the starting-up page; "Keep off" and a restart on another node work then too ("Choose arguments for a service's commands; stop a start in progress")
- [x] **L11** Arguments (D41): owner-defined values for a service's commands, such as the GPU, with defaults and choices, set on the service page or the starting-up page and remembered across restarts ("Choose arguments for a service's commands; stop a start in progress")
- [x] **L10** Nodes (D40): a service that can run on several machines, with the node chosen on the service page or the starting-up page and remembered across restarts ("Let a service run on one of several nodes")
- [x] **L9** Service logs (D39): optional `logs` command per service, `GET .../logs`, a Logs panel on the service page and a "Log command" setting ("Show a service's log on its page")
- [x] **L5** "Keep off" hold: a manually stopped service doesn't wake until resumed (D34) ("Add keep off, tunnel status and the idle command countdown")
- [x] **L6** Host-based routing (`<id>.<domain>`, `HESTIA_SERVICE_DOMAIN`) for browser apps that can't live under a sub-path (D35) ("Allowlist the proxy's host names and serve services by name")

## Deployment

- [x] **X1** Dockerfile: frontend build stage → uv runtime, slim + `openssh-client`; healthcheck on `/health`. Root `Dockerfile`: pnpm build → non-editable uv sync into `/opt/hestia` → `python:3.12-slim` with `openssh-client` and `tini`, user `hestia` (UID/GID build args), ssh drop-in (`BatchMode`, `StrictHostKeyChecking yes`, `UpdateHostKeys no`). `runtime` is the default target. CI `image` job builds both targets and smoke-tests health, the dashboard and a clean stop ("Package Hestia as a container image with a Tailscale Compose setup")
- [x] **X2** Compose with Tailscale sidecar (legacy `docker-compose-tailscale.yml` pattern); config directory mounted writable; SSH key + `known_hosts` read-only, `BatchMode=yes`. `deploy/compose.yaml`: kernel-mode sidecar with MagicDNS and a `/healthz` gate, no published ports, `deploy/ssh` as a read-only `~/.ssh`, 30 s stop grace. A config write through the API into the mounted dir was checked locally; the sidecar itself waits for X3 ("Package Hestia as a container image with a Tailscale Compose setup")
- [x] **X3** Deploy on the tailnet (`hestia:8080`); route Ollama through it (ComfyUI after P5.2). Also confirm on the real host: MagicDNS resolves from the `hestia` container, and `tailscale serve --bg` as written in `deploy/README.md`. Done 2026-12-28: Ollama and both ComfyUI services go through it, MagicDNS resolves in the container, and the serve setup survived a sidecar restart ("Serve field defaults from the config API; add a pre-commit hook")
- [x] **X5** Docs: HTTPS via `tailscale serve` (uvicorn trusts `X-Forwarded-Proto`/`-For` only from `FORWARDED_ALLOW_IPS`, default 127.0.0.1: right for the management listener when `tailscale serve` runs on the same host; covered by `test_auth_live.py`. The proxy listener ignores them; it needs `HESTIA_TRUSTED_PROXIES=127.0.0.1` there, D28); proxied apps share one origin (cookies/storage); bare-metal bind to the tailnet address; restricted SSH user / `authorized_keys` `command=`; remote-shell quoting with `ssh`. `deploy/README.md` ("Package Hestia as a container image with a Tailscale Compose setup")
- [x] **X4** `-ansible` image variant (adds `ansible-core`) (D13). `--target ansible` (`HESTIA_TARGET=ansible` in compose): `ansible-core` in its own venv under `/opt/ansible`, linked into `/usr/local/bin` ("Package Hestia as a container image with a Tailscale Compose setup")

## Bugs found later

- [x] **B1** Shared upstream client kept a cookie jar: one caller's upstream `Set-Cookie` was replayed on other callers' requests (session leak). Jar now rejects all cookies; cookies pass through as headers only. Regression test in `test_proxy_integration.py` (64ffc50)
- [x] **B2** A start that timed out but then came up stayed `failed` and was never idle-stopped. Late starts are now ready only if readiness passes; a service that is up but not ready owes a stop (bd6a61f)
- [x] **B3** `readiness: none` could report ready after `start_timeout_s`. The start command now runs within the start budget, under one absolute deadline (bd6a61f)
- [x] **B4** `upstream` kept userinfo (`user:pass@`), which got persisted and echoed. Userinfo, query and fragment are now rejected, and older files are redacted in views and errors (bd6a61f)
- [x] **B5** Client `X-Forwarded-Proto/Host/Prefix`, `Forwarded` and `X-Forwarded-Port` reached upstreams next to Hestia's own (bd6a61f)
- [x] **B6** The upstream URL join let a base query absorb the path and lost raw encoding (`%2F`); `//x` became `////x`. The raw path suffix is now forwarded (bd6a61f)
- [x] **B7** Registry shape: `$` accepted a trailing newline in ids and env names, a list in place of a service body raised `TypeError`, and `services: []` now loads as empty (bd6a61f)
- [x] **B8** Editing one service failed when the YAML used anchors or aliases (bd6a61f)
- [x] **B9** A comment-only hand edit changed the revision without `config.changed` (bd6a61f)
- [x] **B10** Metrics counted a mid-stream failure after a 2xx as success, and pre-header errors and cancellations as `client_closed` (`upstream_stream_error`, `internal_error`) (bd6a61f)
- [x] **B11** A failed session refetch replaced the dashboard with the setup screen and stopped the stream. A first-load gate now separates setup, session and outage errors (2f2e292)
- [x] **B12** A new session could inherit an old session's pending action or toast. Sign-in now waits for an in-flight sign-out, and a session epoch guards results (2f2e292)
- [x] **B13** `hestia check` passed a path that exists but isn't executable (bd6a61f)
- [x] **B14** `hestia serve --port 0` was ignored (bd6a61f)
- [x] **B15** A timed-out stop check was labelled `http`/`tcp` when a `status` command ran it (bd6a61f)
- [x] **B16** Lifecycle hardening from review:
  - every path into `ready` (late start, `unknown` recovery, boot adoption) requires readiness; liveness only decides cleanup;
  - an unconfirmed stop no longer reopens admission;
  - no launch after the start deadline;
  - a possibly effective failed launch gets one follow-up look (D20, D22, D24) (bd6a61f)
- [x] **B17** Config writes:
  - a symlink retarget or swap during staging could overwrite another file; writes are now pinned to the file read (device and inode), and a mismatch gives 412;
  - credentials leaked through the YAML duplicate-key error and a list-valued `upstream`;
  - temp-file mode is now set before fsync (D27) (bd6a61f)
- [x] **B18** Shutdown:
  - a second signal hung on open connections or skipped the lifespan;
  - a signal during startup raised `IndexError`;
  - a third signal could cut a shielded upstream close.

  Management drains first. Requests are cancelled through their AnyIO scopes. Config writes during shutdown get 503 `shutting_down` (bd6a61f)
- [x] **B19** Lifecycle follow-up look gaps:
  - a manual stop that confirms `cold` drops a pending look;
  - a timeout edit can move the single look earlier;
  - plain `unknown` rechecks wait max(idle, start) instead of the idle timeout.

  A look owed survives a stop (`cold` owing a look). After a launch that may still take effect, the look (or the first recheck of the `unknown` it left) waits out the start timeout the launch had, fixed when the start failed; other `unknown` rechecks wait one idle timeout (D24) ("Settle the lifecycle and runtime leftovers of the architecture review")
- [x] **B20** Config writes still race external editors: an atomic save after the final check is overwritten, and a `chmod` during staging is reverted. A directory or FIFO repoint makes the 412 path raise or block. Fix: pin the parent dir fd and recheck just before the rename; use a nonblocking regular-file check. Done: every step goes through the directory descriptor opened at read (identity rechecked: a swapped directory is 412, and its temp file is cleaned up there); reads are nonblocking and refuse non-regular files (412 `revision: null` mid-write, 422 on read); the last recheck carries a `chmod` over. Left by design (documented in `_commit` and D27): a save or `chmod` in the few syscalls between the last recheck and `rename` (no compare-and-swap on POSIX). ("Pin the config directory for writes and report directory sync failures")
- [x] **B21** `X-Forwarded-For`: no trusted-hop handling; the incoming chain is appended to as is. `HESTIA_TRUSTED_PROXIES` (D28); `hestia serve` runs the proxy listener with uvicorn `proxy_headers=False`. ("Trust forwarding headers only from declared proxies")
- [x] **B22** CI failed at `hestia openapi --check` from 2026-12-05 and skipped the backend tests: CI runs Python 3.14, which words the default 422 description differently from 3.12. `errors()` now sets it ("Fix the 422 description so the schema matches on every Python")
- [x] **B23** On a service's own port (or host name) the browser's automatic `/favicon.ico` request woke the service while the starting-up page was still asking for a node. The page now has its own icon, and icon requests browsers send unprompted get 503 `asleep` from a sleeping service instead of waking it ("Choose arguments for a service's commands; stop a start in progress")
- [x] **B24** The "Start options" panel was added again every second on the page of a service with both `choose` and `logs`: two sibling panels had the same React key. The end-to-end tests now have a service with every option and a run on React's development build that fails on console errors ("Stop the service page repeating a panel")

## Open questions

- [x] **Q1** Repo naming: legacy → `Hestia-Legacy-v2` (private); rebuild takes `Hestia` (see H3, H6)
- [x] **Q2** Proxy prefix stays `/services/<id>`; no bare `/<id>`. Apps that can't live under a sub-path get host-based routing later (L6, D25)
- [x] **Q3** Drivers: `none` + `command` in phase 2; `docker`, `http`, `process`, machine power later (L1–L4). Semaphore dropped (D7, 2026-12-04)
