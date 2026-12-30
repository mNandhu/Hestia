# Hestia redesign plan

- **Date started:** 2026-11-09
- **Status:** Registry, streaming proxy, lifecycle, management API and dashboard implemented.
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
reference services for streaming tokens and long cold starts. Websockets are
proxied on the same routes (phase 5, D29).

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
Such an app gets a port of its own (D32) or, with a wildcard DNS name, a host
name of its own (D35).

Comparable tools: Sablier (scale-to-zero for containers behind Traefik/Caddy),
llama-swap (on-demand llama.cpp processes). Both are tied to one runtime; Hestia's
niche is any service, any host, any start mechanism, behind one small proxy.

## Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Rebuild in a new repo; legacy kept as archive | Little worth keeping; structure was the problem |
| D2 | Monorepo: `packages/backend` (FastAPI, uv), `packages/frontend` (React, pnpm), `packages/e2e` (Playwright) | Gateway, dashboard and browser tests live together |
| D3 | Proxy open on the tailnet; control/config API requires bearer or session auth. Proxy and management (API + dashboard) listen on **separate ports** (revised 2026-12-04, D16) | Tailnet is the perimeter; protect mutations; proxied apps must never share an origin with the dashboard |
| D4 | `hestia.yml` is the source of truth; the dashboard edits it atomically | Git-friendly, readable |
| D5 | Secrets only from env; never written to YAML | Legacy PUT /config leaked env secrets into YAML |
| D6 | Websocket proxy deferred to phase 5 | Not needed for current use |
| D7 | Per-service **driver**. `none`, `command` (phase 2), `docker`, `process` (D36), `http` (D37). **No Semaphore driver** (revised 2026-12-04) | Hestia stays standalone; `command` covers SSH, systemd, docker CLI, tmux and Ansible (`ansible-playbook`) without a server in between; `http` covers Semaphore/Proxmox/HA |
| D8 | Idle stop requires at least `idle_timeout_s` without activity, zero leases and waiters, and no lifecycle operation. The monitor can stop a `ready` service or a `failed` one owing a stop (D24) | Automatic cleanup waits for in-flight streams and requests awaiting admission |
| D9 | A driver initiates start/stop and may report status. Hestia decides readiness using the configured mode (D22) | One readiness policy across drivers |
| D10 | `command` runs an argv list (no shell), with a timeout; exit 0 = success. Start must return (launch in background), never run the server in the foreground. Commands should be idempotent | Predictable, no quoting/injection surprises; `[sh, -c, "..."]` is the explicit opt-in to a shell |
| D11 | After stop exits 0, liveness must observe `stopped` within `stop_confirm_s` or the result is `stop_unconfirmed` and the service goes to `unknown`. After a stop command error, assess once: observed `stopped` still means success (the command error remains in `last_error`); otherwise the stop fails and the assessment settles the state. It can restore `ready` only if readiness passes, leave a service that's up without readiness `failed` owing a stop, or leave it `unknown` if undecided | Exit code alone can lie; a failed probe isn't proof of shutdown |
| D12 | Child processes get `PATH`, `HOME`, `LANG` plus the vars listed in `env:`; `SSH_AUTH_SOCK` is opt-in (D16). No `${VAR}` interpolation into argv | Secrets stay in env; the registry rejects `HESTIA_*` names in `env:` |
| D13 | `hestia check` and the service view report per-service `executable_not_found` problems with an install hint (e.g. `ansible-playbook` → `uv tool install ansible-core`). The gateway can still start | Report missing tools without taking other services down |
| D14 | Health check is optional: `health_path: null` disables HTTP probing and makes `tcp` the default readiness mode (D22). Optional `status` command for things a probe can't see, e.g. tmux (exit codes in D18) | Some services have no health endpoint; tmux has no other way to report state |
| D15 | Management API contract: response/error models declared in FastAPI, stable `operationId`s, OpenAPI schema exported for the dashboard's generated TypeScript types; live state over SSE (`GET /api/v1/events`, D23) | The dashboard gets a typed client and live service state |
| D16 | The dashboard/API can edit services including commands and `env:` grants. A key holder can execute commands on hosts Hestia can reach when the edit tier permits it. Management has its own port (`HESTIA_ADMIN_PORT`), and the dashboard uses an HttpOnly `SameSite=Strict` cookie (D26). Config changes go into bounded history; `HESTIA_CONFIG_EDITS` controls write access (D27). `SSH_AUTH_SOCK` passes only with `ssh_agent: true`. The runner captures bounded output tails internally. API views and SSE expose error kind and exit code without command output (except `logs`, D39) | Protect the key from proxied apps and keep command output out of views |
| D17 | **Request lease.** Under the service lock, a managed request takes a lease when `ready` (`in_flight += 1`) or waits. Claiming a stop closes admission atomically. Idle stops require zero leases; manual stops drain unless forced (D24). A lease is released exactly once, including cancellation before the response starts | An admitted stream is counted until its response closes |
| D18 | **Observation** is tri-state: `running` / `stopped` / `unknown`. HTTP readiness accepts `health_ok_status` when configured, otherwise any 2xx. Liveness uses `status` if configured (exit 0 → running, an exit in `stopped_exit_codes`, default `[3]`, → stopped, otherwise unknown), else TCP (connected → running, all addresses refuse → stopped). An inconclusive look, such as a timeout or DNS failure, is `unknown`. Assessments check readiness first and use liveness when needed (D22); stop confirmation uses liveness. Service state, last observation and last operation error are separate fields | A tailnet outage must not read as stopped; a listening port alone cannot identify a service on a shared port, so give those services a `status` command |
| D19 | **Ownership.** Activity, leases and operations belong to a runtime instance. Definitions with the same lifecycle key keep the instance. A change to its lifecycle key (upstream, driver, start/stop/status, env grants, SSH agent access or effective readiness mode) is rejected with 409 while it has a lease, waiter, operation or control reservation. Replaced and removed instances are relinquished (D27). One Hestia per managed target | Keep an old instance's work from interfering with its replacement |
| D20 | **Command execution.** Commands run in their own process groups with stdin at `/dev/null`, cwd at the config directory and stdout/stderr drained into a combined 16 KiB tail. The global cap (default 4) reserves one slot for stops. `command_timeout_s` runs from slot acquisition. Start also has an absolute deadline covering slot wait, setup, spawn and execution (D21), checked inside the spawn task. Timeout ends the process group with SIGTERM, a 5 s grace and SIGKILL if needed. A launch that may have run (command timeout, signal exit or readiness timeout) gets a bounded assessment; if it still appears down, a follow-up look is owed (D24). Errors include `executable_not_found`, `exec_failed`, `command_failed` (exit code) and `command_timeout`. Executables are checked by PATH lookup and unset `env:` names fail config validation. SSH commands are re-parsed by the remote shell | Bound execution and account for launches that may already have taken effect |
| D21 | **Waiting.** A lifecycle operation has one shared result and outlives individual waiters. Each request's wait (including a stop already in progress) is bounded by `start_timeout_s` at admission. The start operation has its own `start_timeout_s` budget for the command and readiness together. Command cleanup and the assessment of a late start have separate bounds (D20, D22). Waiters free their `max_waiting` slot on exit. Admission leaves the request body unread | Bodyless requests free their slot on disconnect. A disconnect on a request with a body can go unnoticed until the wait ends because ASGI reports it through `receive()` |
| D22 | **Readiness modes** (`readiness:`): `http` (default with a health path), `tcp` (port accepts connections, default with `health_path: null`), `command` (`status` exit 0 must mean serving), `none` (on-time start exit 0 is assumed ready). When assessing a late start, boot state or recovery, a service is ready only if its readiness check passes. If it fails, liveness establishes whether the service needs cleanup. For `none`, an assessment assumes readiness only if liveness (`status`, else TCP) finds it running. Assumed readiness is marked in views | A service that is up can still be unready |
| D23 | **SSE.** On connect and reconnect the stream starts with a full snapshot, then sends typed deltas with a monotonic sequence and schema version. Heartbeat defaults to 15 s of silence. On queue overflow the server sends `reset` and closes the stream. The dashboard reconnects for a fresh snapshot. Auth uses the dashboard cookie or API-key header. Control routes wait a bounded time for the result and otherwise return 202 pending. SSE emits finished operations. Each service has an in-memory ring of its last 50 operations. The snapshot sends up to 10 per service. Operation records, metrics and `operation.finished` count operations, not actions: only the lifecycle authors a record, one per start or stop it ran. An action that runs none, such as starting a `ready` service, a start or stop settled by its observation from `unknown`, or a 409 `state_unknown`, adds no record. Every control response carries an `action_id`. After a 202, the action's end is the SSE `action.finished` with that id (outcome, error or lifecycle refusal). It is not in history or metrics, and is sent even if the service is removed right after. A replaced or removed instance's reports are dropped (D19) | A fresh snapshot handles gaps without replay |
| D24 | **Owner policy.** Manual stop drains unless `force=true`; a subsequent request can wake the service again. Boot assesses managed services in the background: ready → `ready`, up without readiness → `failed` owing a stop, down → `cold`, undecided → `unknown`. The idle monitor stops idle services that are ready or owe a stop (D8). With idle monitoring enabled, it also looks again at `unknown` services once per idle timeout, and at services that owe a look (`failed`, or `cold` after a stop since) one idle timeout after the failed start. After a launch that may still take effect, that look, or the first recheck of the `unknown` it left, also waits out the start timeout the launch had, whatever a later edit sets. A down result clears an owed look and leaves the state as it is. Failed starts back off for proxy requests (503 `start_cooldown`); manual starts bypass the cooldown. Anyone on the tailnet may wake a service, and traffic bypassing Hestia is invisible to the idle monitor | Giving a service a driver opts it into lifecycle management |
| D25 | Root-relative redirects and HTML are never rewritten; apps that can't live under a sub-path get their own port (D32) or host name (D35) | Rewriting is a bottomless pit |
| D26 | **Management auth.** One principal, full access. Scripts send `Authorization: Bearer <key>` (constant-time compare). `POST /api/v1/session` trades the key for a signed, expiring HttpOnly `SameSite=Strict` cookie. Rotating the key invalidates it; `DELETE` clears it. Login attempts and wrong bearer keys are rate-limited. A rejected key returns 401 `unauthorized` when under the limit. The guard applies to methods other than GET, HEAD and OPTIONS. If headers indicate a body, the guard requires `application/json` (415 otherwise). A present `Origin` must match the management origin (403 otherwise). Without `Origin`, the guard requires `Sec-Fetch-Site: same-origin` or an `Authorization` header. HTTPS uses the `__Host-hestia_session` cookie name. The proxy strips Hestia's session cookies in both directions. Proxied apps share one origin | Cookies ignore ports; the separate management listener and origin guard protect the dashboard |
| D27 | **Config edits.** `GET /api/v1/config` returns the disk revision (file hash) as `ETag` and also reports the running revision. Writes require `If-Match` (428 if missing, 412 if stale): `PUT /api/v1/config` for the whole registry or `PUT`/`DELETE /api/v1/config/services/{id}` for one service. `HESTIA_CONFIG_EDITS` sets the highest allowed tier (default `exec`, above `routing` and `tuning`); `off` disables writes. Adding or removing a service requires `routing`; supplied fields on a new service also need their own tiers. Disallowed edits get 403 `edit_locked`. D19 also blocks removal during operations or reserved control actions, and reusing an id while its removed instance still has work. Existing leases can finish on the removed instance. A reserved restart keeps the same instance through both steps. See the write path below | Single-service edits avoid merge-patch ambiguity for fields where `null` is meaningful |
| D28 | **Forwarding headers.** `HESTIA_TRUSTED_PROXIES` (comma-separated IPs/CIDRs, default empty, invalid values fail startup) names the peers allowed to speak for the client. For any other peer the proxy ignores incoming `X-Forwarded-For/Proto/Host` and `Forwarded` and sends `X-Forwarded-For: <peer>` with the actual scheme and `Host`. For a trusted peer it appends the peer to the incoming chain and keeps its proto and host. `Forwarded` and `X-Forwarded-Port` are always dropped. The proxy listener runs uvicorn with `proxy_headers=False`, so the access log and `request.client` stay the real peer; the management listener keeps uvicorn's `FORWARDED_ALLOW_IPS` handling (D26 HTTPS) | A client can't forge its address or scheme to an upstream; a TLS terminator in front of the proxy port is declared once |
| D29 | **Websockets.** A handshake on `/services/<id>/...` is admitted like a request (it waits for a cold start; a client leaving frees its waiter slot). The upstream socket is opened with the `websockets` client (no env proxy, the same request headers as HTTP minus `Sec-WebSocket-*`, the client's subprotocol offer); the client is accepted with the upstream's chosen subprotocol and its handshake headers. A client leaving while the upstream handshake is pending also ends it. Refusals before accept are HTTP responses: admission and upstream errors as for HTTP, an upstream refusal (redirects included: never followed) with its own status and body, up to 1 MiB (larger is a 502). Messages are relayed one at a time (at most 4 queued from the upstream); extensions are per hop. Writes to the upstream are bounded by `read_s`; an upstream that stops reading ends the session with 1014. Close codes and reasons pass through; ones that can't be sent become 1000/1001, and an upstream that drops without a close frame is 1014 to the client. An open socket holds its lease for its whole life: no idle stop, a non-forced stop drains until it closes, and lifecycle config edits to that service get 409 `service_busy`. The service view reports `open_sockets` (part of `in_flight`) and `draining` (the waiting action: `stop`, or `restart` in a restart's stop phase); the dashboard shows a waiting stop as "Waiting for sockets to close" with a "Stop now" override. A forced stop (or one escalated by `force=true`) closes the service's open sockets with 1001 before its stop command runs, and any socket accepted after that point at once. Shutdown closes sockets with 1012 once the management listener is done (uvicorn's own shutdown; `serve_listeners` leaves websocket connections to it). uvicorn's handshake log lines (query string included) are filtered out; `hestia.access` logs sessions as `method=WS` | Long-lived browser sockets (ComfyUI progress) must keep the service up; a socket that outlives its service is never the intended case |
| D30 | **Tunnels, pinned CAs, Origin rewrite.** `tunnel:` (argv, `exec` tier) is a command Hestia keeps running while the service is configured, e.g. `ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:17670:127.0.0.1:7670 gpu-box`, so an upstream can stay bound to loopback on its host. The upstream then names the tunnel's local end and must be a loopback address. The tunnel runs for the instance's life, outside the cold/ready state machine: started when the instance is installed, restarted when it exits (1 s doubling to 30 s while it keeps failing fast), ended (process group) when the instance is replaced while idle, removed, retired and done, or at shutdown. It uses the service's `env` and `ssh_agent` (allowed on `driver: none` with a tunnel) and doesn't count against `HESTIA_MAX_COMMANDS`. It is up once its local port accepts; a request or websocket handshake waits up to `connect_s` for that, then connects anyway. `readiness: tcp` is refused with a tunnel on a managed service (the local port accepts while the far end is down). A missing executable is a load-time problem (`purpose: tunnel`). `tls_ca:` (PEM text, `routing`) pins the certificates an https upstream must chain to, instead of the system CAs (X.509 strict mode off, for self-signed certificates); the instance gets its own upstream client and websocket TLS context. `rewrite_origin:` (bool, `routing`, default off) replaces an `Origin` equal to Hestia's client-facing origin (scheme and host as sent in `X-Forwarded-*`) with the upstream's origin, on HTTP and websocket hops; any other `Origin` passes unchanged. `tunnel` and `tls_ca` are lifecycle-key fields. The tunnel's process group is ended on every exit path (SIGKILL at once if shutdown interrupts the grace) and gets SIGTERM if Hestia dies (Linux `PR_SET_PDEATHSIG`). A pinned certificate may be a leaf; it must name the upstream host (`localhost` through a tunnel). The service view shows the tunnel (`up`, `age_s`, `last_error` with the exit code but never the command's output, D16; the log has its last stderr line) and an event goes out when that changes. A released instance's own client stays open for 60 s (a request may have picked the instance just before the swap). Trade-off of `rewrite_origin`: without `HESTIA_PUBLIC_HOSTS` (D35) a DNS-rebinding page (its name resolving to Hestia, `Host` and `Origin` both its own) passes the upstream's Origin check; the same page could already read any proxied service through Hestia, so the rewrite adds no new reach | Remote GPU apps (ComfyUI) listen on loopback with a self-signed certificate; exposing them on `0.0.0.0` isn't acceptable. ComfyUI's CSRF check compares `Origin` with a loopback `Host`, which a tunnel always presents; rewriting only same-origin requests keeps its protection against other sites |
| D31 | **"Starting up" page.** A top-level browser navigation (`GET` with `Sec-Fetch-Mode: navigate` and `Sec-Fetch-Dest: document`; on plain HTTP, where browsers send no fetch metadata, `Upgrade-Insecure-Requests: 1` with `Accept: text/html` and no `X-Requested-With`) to a managed service that isn't `ready` gets `503`, `Retry-After: 2`, `Cache-Control: no-store` and the page, instead of waiting for the start. The proxy wakes the service in the background like a request would (cooldown, queue limit; one wake per instance; the lease is released at once, so the idle clock starts at ready). The page (its own Vite build, `web/_hestia/`, assets under `/_hestia/assets/`) polls `GET /_hestia/status/<id>` (state, seconds in it, the usual duration of a good start (median of the last five), a failed start's kind and exit code only, cooldown left, whether anything is under way) and reloads into the app once it's ready; a cold or unknown service with nothing under way (stopped meanwhile, wake refused) makes it load itself again every 4 s, which wakes it. Status polls log at debug. Without a built dashboard a plain page that refreshes every 3 s. `wake_page: false` (tuning) turns it off per service; `none` services never get it. `/_hestia/` is reserved on the proxy listener | Opening ComfyUI on a phone shouldn't be a spinner for two minutes with no sign anything is happening; API clients and websockets keep D21's wait |
| D32 | **A port per service.** `port: <n>` (optional, static, `routing` tier) also serves the service at the root of its own listener on the proxy's host: one uvicorn server per port in the proxy's process, opened after the proxy and closed before it, following config writes (a removed port stops accepting at once and drains like the proxy). Each request is mapped onto `/services/<id><path>` and goes the proxy route's way (admission, lease, wake page, websockets, metrics, access log), with no `X-Forwarded-Prefix`; the owner is looked up per request. `/_hestia/` stays Hestia's there, its status for that service only. Ports are unique, never the proxy or dashboard port and never a loopback upstream's port (a tunnel's local end: Hestia would take it and proxy to itself); `hestia serve` and `hestia check` refuse such a file, config writes a 422. The listeners open once the dashboard's has (a port can't keep it from starting) and bind every address the proxy's host resolves to; a removed port's socket closes at once (it can be added back right away). A port that can't be bound is logged and tried again at the next config write. Static, not assigned at run time: a bookmark, a phone's home-screen icon and a `tailscale serve` mapping need the same port every time | D25's host routing needs DNS names per service (MagicDNS has no wildcards); a port works on any tailnet today, for apps like `comfyui-login` that redirect and post to `/login` |
| D33 | **Idle command.** `idle_command` (argv, `exec` tier, lifecycle key) with `idle_command_after_s` (`tuning`, less than `idle_timeout_s`) runs once per idle period on a `ready` service with no leases, waiters or operation, while the service stays up. It never moves the state or the idle clock, requests are served while it runs, and a failure is only logged. The idle stop waits for a running one. The service view shows its delay and where it is in the current idle period (`waiting`, `running`, `done`, `failed`) | A step between "in use" and "stopped": ComfyUI's `/free` gives GPU memory back after 15 minutes, the stop follows at 30. A command, not a built-in HTTP call, so its credentials can stay on the service's host |
| D34 | **Keep off.** `POST .../stop?hold=true` (on an asleep service too) also holds the service: until it is resumed, a request never starts it and gets 503 `held`, from the moment the hold is taken (also while the stop drains). A service that is still up (the stop failed, or it was started outside Hestia) serves requests as usual, and a request to an `unknown` one still looks. `POST .../resume` ends the hold without starting; a manual start or restart ends it too. The hold carries over a config edit that replaces the instance. It is kept in memory only: restarting Hestia ends it. A held refusal changes nothing in the service view, so a client that keeps polling doesn't fill the event stream. The wake page says the service is kept off and doesn't wake it | D24's "a request wakes it again" makes a stop useless against a client that polls every few seconds (Moire and ComfyUI). A file for the hold would be the only state besides `hestia.yml`; losing it fails towards serving |
| D35 | **Host names.** `HESTIA_PUBLIC_HOSTS` (comma-separated names, no ports; default empty: any name) lists the names the proxy listener and the services' own ports are reached under. Once set, a request under another name gets 421 `unknown_host`; IP addresses and `localhost` always pass, as a DNS-rebinding page needs a name of its own. Behind a trusted proxy (D28) both `Host` and `X-Forwarded-Host` must pass. With `HESTIA_SERVICE_DOMAIN=<domain>`, `<id>.<domain>` on the proxy's port serves that service at the root, like its own port does (D32: same mapping, wake page and access log, no `X-Forwarded-Prefix`), and passes the allowlist; a name listed in `HESTIA_PUBLIC_HOSTS` stays Hestia's own; a name with no such service is treated like any other. The names have to resolve to Hestia: a wildcard record in the user's own DNS. The dashboard's Copy URL then gives that name. The management listener has its own origin guard (D26) | Closes the DNS-rebinding gap noted in D30, `rewrite_origin` included. Names give each app its own origin (cookies, storage) and work for apps that break under a sub-path; opt-in because MagicDNS has no wildcards |
| D36 | **`docker` and `process` drivers.** `docker` starts and stops an existing `container:` through the Docker Engine API at `docker_host` (`unix://` socket, the default, or plain `tcp://`); Hestia never creates or removes one. `process` runs `run:` (argv, stays in the foreground) as Hestia's own child in its own process group, ends it with SIGTERM, then SIGKILL after `stop_confirm_s`, and takes it down when Hestia itself stops. Both know the exact state, so they take no `status`, and that state wins over a readiness check some other server on the port answered. A process that ends during its start fails that start at once, and one that ends by itself later is reported as `process_exited`; a container that does is noticed at the start timeout or the next look. Its output goes to the log only (`hestia.process`, debug; the last line with the exit). All these fields are `exec` tier and in the lifecycle key | Exact state without a `status` command and its exit codes. Reaching a Docker Engine means root on its host, hence `exec`; TLS to an Engine is left out (use `command` over ssh) |
| D37 | **`http` driver.** `start_request` and `stop_request` (`url`, `method`, `headers`, `body`, `tls_ca`) start and stop the service; any 2xx is a success, anything else (a redirect too) a failure. `${NAME}` in the url, a header value or the body is filled from Hestia's environment when the request is sent, and must be listed in `env`. `status` stays an optional command. Error messages never name the URL or repeat the answer. Edited in `hestia.yml` only: the dashboard shows the driver but not its requests | Proxmox, Home Assistant, Semaphore and the like without a wrapper script (D7), with their tokens out of the file (D5) |
| D38 | **Wake-on-LAN.** `wake_on_lan` (`mac`, `broadcast`, `port`, `wait_for`) on a `command`, `docker` or `http` service wakes its machine before the start: magic packets every 3 s until `wait_for` (`host:port`) accepts a connection, within `start_timeout_s`. With `driver: command`, `start` may be left out when the machine starts the service by itself; `wait_for` is then optional. For such a service, an address that doesn't answer at all counts as stopped. Putting the machine to sleep is the service's own `stop` (`ssh box systemctl suspend`), so only one service per machine should do it. Hestia's host has to be on the machine's LAN. Edited in `hestia.yml` only | Suspending needs a login on the machine, which `stop` already covers; a machine as an object of its own, shared by several services, waits for a real need |
| D39 | **Service logs.** `logs` (argv, `exec` tier, any driver, not a lifecycle key) prints a service's recent log lines and exits, e.g. `ssh box journalctl -u app -n 500`. `GET /services/<id>/logs` runs it on request, for at most 15 s, and returns the last 128 KiB as plain text (escape sequences and redrawn lines removed). It never wakes the service or counts as activity; concurrent readers share one run; the commands have a runner of their own, so they never take a start's slot. A failure is a 200 with `error` and whatever was printed. The dashboard reads it only while the service page's Logs panel is open, every 5 s while the end is in view. This is the one place a command's output reaches the API (exception to D16): the operator names the command for that purpose, and it needs the API key. Not stored, `Cache-Control: no-store` | Seeing why a service misbehaves without a shell on its host. A bounded read fits the command runner and leaves nothing running; a follow stream would hold an ssh session per viewer |
| D40 | **Nodes.** `nodes` (names, `exec` tier, lifecycle key, `command` driver only) lists the machines a service can run on, one at a time; `{node}` in `start`, `stop`, `status`, `idle_command` and `logs` is the one in use (`start`, `stop` and `status` must have it). The first is the default; the choice is changed with `PUT /services/<id>/node` and kept in `hestia.state.json` next to `hestia.yml`. It changes only while the service is down: up, or on its way, the PUT gets 409 `node_in_use` and `POST .../restart?node=` moves it (stop on the old node, switch in the same step as `cold`, start on the new one). In `unknown` it may change, to get away from a machine that doesn't answer. A new node starts without the old one's backoff or error. Before a start and in every assessment all nodes are asked for `status` at once (15 s): a copy found running elsewhere is taken over, never doubled; a node that can't answer counts as not running it. A config edit that drops the node the service is up on gets 409. Of overlapping moves the last one counts. `ask_node: true` (tuning, needs two nodes to matter) makes the starting-up page ask for the node, last one marked, instead of waking the service; `POST /_hestia/start/<id>` takes the pick (same-host pages only, one of the listed nodes, only while the page would ask). Every other request uses the last node at once, and the page follows. `{node}` doesn't work in `upstream` or `tunnel`: the nodes must share an address. Not with `wake_on_lan` | The same ComfyUI runs on whichever cluster machine has room. The state file is the only state besides `hestia.yml`, and only a preference: losing it costs a wrong default, since what runs is always looked up |
| D41 | **Arguments.** `arguments` (by name; `exec` tier, lifecycle key, `command` and `process` drivers) are values the owner chooses for a service's commands: `{gpu}` in `start`, `stop`, `status`, `idle_command`, `logs` or `run` is the value in use (`start` or `run` must have it). Each has `choices`, a `default` (the first choice if left out) or both, and an optional `label`. They follow the node's rules (D40): set with `PUT /services/<id>/arguments` while the service is down (else 409 `arguments_in_use`), or with `arguments` in the body of `POST .../restart`; kept in `hestia.state.json`; a new value starts without the old one's backoff or error; a config edit that would change a value the service is running with gets 409. Without `choices` a value is typed freely, limited to letters, digits and `_ . , : / @ % + = -` and not starting with `-`; listed choices and the default are the owner's own text and may be anything printable. `ask: true` (needs `choices`) makes the starting-up page ask for it. Defined in `hestia.yml` only: the config form keeps them but doesn't edit them | Which GPU, model or profile to start with is a choice per start, not a config edit. Commands often pass a value to a remote shell (`ssh box "run.sh {gpu}"`), so a management client that may not edit commands (D27) must not be able to write shell syntax into one |
| D42 | **Stopping a start.** A stop during `starting` takes over at once: the start command is ended (SIGTERM, 5 s, SIGKILL), then the stop command runs and is confirmed as usual. Requests waiting on the start get 503 `start_cancelled`, a waiting `POST .../start` gets 409 `start_cancelled`; the next request may start it again unless it is kept off (D34). An open starting-up page doesn't wake it again by itself. That page has a "Cancel start" button (`POST /_hestia/cancel/<id>`, no login, same-host pages only): it does the same, but only to a start in progress, never to a service that is up. If the start command hadn't returned yet, what it launched may still come up, so the service gets one more look after its start timeout. A restart during a start (with another node or arguments, say) cancels it the same way, but waiting requests stay for the new start. The start is recorded as `cancelled` and causes no backoff | A start with the wrong node or GPU, or one that will never be ready, otherwise holds the service for all of `start_timeout_s` |
| D43 | **Choosing by command.** `choose` (`exec` tier, lifecycle key, `command` and `process` drivers, needs `nodes` or `arguments`; `command` also needs `status`) prints the combinations worth starting with, best first: `node=`, `<argument>=` and optional `reason=` lines, a blank line between options. Values follow the rules of D40 and D41; a name left out keeps its value; a block with only a `reason` is a note. Only stdout is read. A start runs it (15 s, within the start's budget) after the look for a copy that already runs, and uses the first option; no options and exit 0 keeps the last choice. A failure or unusable output fails the start with `choose_failed`, before the start command, with the usual backoff, which an explicit choice ends: its values were not tried. The owner's own choice pins the service until `PUT /services/<id>/choice` with `automatic` (kept in `hestia.state.json`). `GET /services/<id>/options` runs it to look; `run=false` returns the last answer. With `ask_node` or an argument's `ask` the starting-up page asks for the whole combination from that list, the rest under "Other options"; the pick counts for one start (on a pinned service it is the new pin), and the command isn't run again for it. The page runs it when opened (sharing an answer for 10 s) and once each time it starts asking again. Reasons go to the dashboard, the history and an asking page; output only to the dashboard; public 503s get neither. Two services starting at the same moment may choose the same GPU | Which machine or GPU is free is the owner's knowledge (`nvidia-smi`, a queue, a price): a command keeps Hestia free of any vendor or ranking |

**D27 write path.** Under the config lock, resolve the target and open its
directory once; every later step goes through that directory descriptor. Read
the target through one nonblocking descriptor with `O_NOFOLLOW`, refusing
anything but a regular file (422; a FIFO or device never blocks), and record
the directory's and the file's device and inode and the file's mode. File I/O
runs in a small bounded pool of daemon threads, so writes abandoned on a stuck
disk can't pile up threads. Validate and stage a temp file
(`.hestia.yml.<random>.tmp`) with the original permission bits set before file
fsync. Startup removes such temp files left in the config directory (regular
files with exactly that name shape).
The disk view masks upstream credentials and omits values from malformed `env:`
entries. YAML parse errors use fixed wording and a location when available.
Round-trip YAML keeps comments where possible. Inherited keys get local
overrides, and dropping an inherited key flattens the merge. Shared nodes are
never edited in place. An alias can become a merge with overrides when its
anchor is defined elsewhere, or the edited node can become a plain copy.
Flattening keeps unchanged inherited nodes that have an anchor as aliases of
it; other inherited values become plain copies. If needed, retry with
edited services as plain copies. The rendered YAML must
read back with the intended services and the full mapping outside `services`
unchanged.

Before committing, refuse writes while `Runtime.closing` (503 `shutting_down`).
Recheck the resolved path, directory identity, file identity and revision (412
on conflict, including a symlink retarget to another regular file, a swapped
directory, or a path that is no longer a regular file, which reports
`revision: null`). Check D19, recheck once more, carry over a permissions
change made since staging, atomically replace the file if changed, swap the
running registry and publish changes in one synchronous step. Then attempt to
sync the directory. A directory fsync failure is logged as a warning; the write
still returns 200, with `synced: false` (the dashboard says so in its toast).
Remaining window: POSIX `rename` is no compare-and-swap, so an external save
or `chmod` landing in the few syscalls between the last recheck and the rename
is overwritten.
History and SSE describe the running transition:
`revision_before` is the previous running revision, or the pre-write disk
revision when there was no running revision. Hand edits load on restart or as
part of a successful API write against the current file.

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
  one result per operation (D21); readiness gates admission, including when an
  assessment finds a service ready after the start deadline (D22). Waiters
  still have their own deadlines. A failed start returns an error to its waiters
  that are still waiting (503 `start_failed`). New requests can get
  `start_cooldown` while backing off (D24).
- `unknown` is left only by a fresh observation; no start/stop is issued from it
  without one (D18).
- Single-flight wake: concurrent requests to a cold Service trigger one start.
- Bounded wait queue per Service (`max_waiting`) → 503 `queue_full`.
- Drivers behind one small interface (`start()`, `stop()`, `status()` with an
  optional status command):
  - `none` — proxy only, with on-demand health checks.
  - `command` — `start`, `stop`, optional `status` argv lists; `command_timeout_s`;
    `env:` passthrough, `ssh_agent` opt-in (D10–D13, D16). Runs via
    `asyncio.create_subprocess_exec` under the rules in D20.
- Idle monitor: one asyncio task claims idle stops and scheduled reassessments
  (D8, D24). Requests arriving during `stopping` wait before seeking admission.
- Startup reconciliation assesses managed services concurrently without blocking
  app startup (D24).
- Tests with real tiny scripts as commands (no mocks of subprocess): success,
  non-zero exit, timeout + process-group kill, missing executable, concurrent
  wake, both sides of the lease/stop race, request during stop, idle stop skipped
  while streaming, unconfirmed stop → `unknown`, `tcp` readiness. Real-socket
  (uvicorn) tests for a cold POST with a streamed body and a client disconnecting
  while waiting.

Example entry under `services`.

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
- Shutdown: the first SIGINT or SIGTERM closes both listeners to new connections
  and ends SSE. Management gets up to 10 s to drain requests while the runtime
  stays live, then the proxy drains. The second signal refuses config commits, aborts connections
  and cancels requests through their AnyIO scopes. The proxy lifespan still
  cleans up the runtime. Further signals add no cancellation.
- `POST /api/v1/services/{id}/start|stop|restart` (driver services only; stop
  drains unless `force=true`, D24); returns the result or 202 pending (D23).
- `GET/PUT /api/v1/config`, `PUT/DELETE /api/v1/config/services/{id}` (D27):
  `If-Match` revision → validate → atomic write (temp file + rename in the config
  directory) → hot-swap Registry under D19; edit tiers via `HESTIA_CONFIG_EDITS`;
  bounded config change history. Writes answer `ConfigWriteView` (the config
  plus `synced`).
- `hestia serve` requires `HESTIA_API_KEY`. Protected management routes accept
  bearer or session auth. Login and logout are public and subject to the
  management origin guard (D26). Proxy stays open.
- Structured access log as pure ASGI middleware; basic metrics as JSON (`GET /api/v1/metrics`).
- API contract (D15): declared response + error models, stable `operationId`s,
  `openapi.json` exported by a `just` recipe and checked in CI.
- `GET /api/v1/events` (SSE) per D23: snapshot on connect, typed deltas, heartbeat.

### Phase 4 — Dashboard
- `packages/frontend`: React + react-router + TanStack Query + Tailwind; builds
  into the backend package, served on the management port; Vite proxies `/api` in dev.
  API types generated from `openapi.json`; live updates from the SSE stream.
- Service list with state, in-flight, idle time, last error and recent start/stop
  history, start/stop/restart controls, and a config editor.
- `packages/e2e`: Playwright against a fake upstream and script-based `command` drivers.

### Phase 5 — Websockets
- Websocket proxy on the same route; open sockets count as in flight.
- Route a ComfyUI client through Hestia; verify long cold start tolerance.

### Later (not scheduled)
- Done since: `docker` and `process` drivers (D36), `http` driver (D37), wake-on-LAN (D38).
- A machine shared by several services: suspend it once all of them are idle (D38).

### Deployment (planned)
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
