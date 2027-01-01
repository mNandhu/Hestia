# Hestia

On-demand service gateway for home labs. Proxies `/services/<id>/...` to HTTP
services on the tailnet. Drivers: `none` (proxy only); `command`, `docker`,
`process` and `http` (wake on request, stop when idle). Ollama/ComfyUI are test references.
Glossary: `CONTEXT.md`. Plan: `docs/redesign-plan.md`. Work items:
`docs/TRACKER.md` — tick the item (with commit hash) in the same commit as the work.
Previous implementations: `Hestia-Legacy-v2` on GitHub, older generation cloned at `../Hestia-Legacy` (archives — don't port code from it
without checking the plan's "dropped" list).

## Commands

`just` lists recipes. `just dev` runs the gateway (proxy :8080, management :8081,
Python reload) and Vite. `just dev-api` runs the gateway alone. Both sync the
backend venv and check the API key and registry before starting. `just web` runs
Vite alone, using `HESTIA_ADMIN_URL` or `HESTIA_ADMIN_PORT` from env or root `.env`.

- `just test [-k x]` runs pytest from `packages/backend`, where its config lives.
  From the root, use `uv run --project packages/backend ...` for other Python commands.
- `just openapi` regenerates the schema and dashboard types. CI runs
  `uv run hestia openapi --check` in the backend and `pnpm gen:check` in the frontend.
- `just hooks` turns on the pre-commit hook (`.githooks/`: Ruff check and format on staged backend Python).
- `just lint` runs Ruff, dashboard Oxlint and `tsc -b`. `just fmt` fixes backend
  formatting. `just check` validates the registry. `just web-build` builds the dashboard.
- `just e2e` needs `pnpm install` and `pnpm --dir packages/e2e exec playwright install chromium`.
  Run other dashboard scripts with `pnpm --dir packages/frontend <script>`.

## Layout (`packages/backend/src/hestia/`)

- `api/` — thin routers. Map domain errors to HTTP; no logic.
- `services/` — logic, flat `<area>_<thing>.py` files. `upstream_tunnel.py` (D30) runs a
  service's `tunnel:`; `service_instance.Upstream` is how an instance reaches its upstream
  (its client, pinned TLS context, tunnel): proxy, websocket and probes go through it.
  `api/wake.py` (D31): the "starting up" page for browser page loads of a sleeping service, and
  `/_hestia/status/<id>`. The page is its own Vite build (`vite.wake.config.ts`, `src/wake/`) into `web/_hestia/`; `scene.ts` draws it on one canvas.
  `api/service_port.py` (D32): a service's own port maps requests onto its `/services/<id>` route;
  `cli.PortListeners` runs those listeners next to the proxy and follows config writes.
  `api/hosts.py` (D35): the host allowlist and `<id>.<domain>` names, as ASGI middleware.
  `driver_<kind>.py` (D36–D38): `runtime.py` builds them; `driver_waking.py` wraps one for `wake_on_lan`;
  `child_process.py` is shared by `driver_process.py` and `upstream_tunnel.py`. A driver-only field goes in `ONLY_WITH_DRIVER` (`registry.py`).
  `service_logs.py` + `Runtime.read_logs` (D39): the `logs:` command behind `GET .../logs`, on a runner of its own.
  `service_nodes.py` (D40): the node in use, `{node}` lookups (`locate`, `NodeDriver`). Only the lifecycle or its running operation changes the node.
  `service_arguments.py` (D41): `{name}` values for commands and `Choice` (node + arguments, applied together by the lifecycle).
  `service_options.py` (D43): the `choose` command; `ServiceOptions` parses it and holds automatic/pinned, `NodeDriver` or `ChoosingDriver` run it before a start.
  What it prints is never in `str(OperationError)`: its reason travels as `OperationError.reason`, for authenticated views.
  `registry.fill_in` puts both into an argv. `state_store.py`: `hestia.state.json` (`StateStore`), for both.
- `core/` — settings, logging.
- `main.py` — `create_app(settings, registry, transport)` returns the proxy app (owns the
  lifespan); the management app (`/api`, own port, API key) is `app.state.admin`, same `Runtime`.
  The last two args are test injection points.
- `web/` — the built dashboard (gitignored; `just web-build` writes it). `api/web.py`:
  the management listener serves it after the API routes with an SPA fallback.
  `HESTIA_WEB_DIR` overrides the package directory.
- For vendored API docs assets, see `api/docs_assets/README.md`.
- Tests in `packages/backend/tests/`: `test_<module>.py` unit,
  `test_<x>_integration.py` through the ASGI app, `test_*_live.py` through real uvicorn.

## Dashboard (`packages/frontend/src/`)

Spec: `docs/design/README.md`; reference: `docs/design/prototype.html`.
- `api/` — `client.ts` (typed `api`, `unwrap()` → data or `ApiError` with `kind`), `query.ts`
  (`queryClient`, `keys`), `session.ts`, `queries.ts` (config, metrics, on-demand `healthQuery`).
  `live.tsx` is the sole writer of services, recent operations and the running
  revision (its hooks, types and `LiveContext` live in `liveState.ts`); pages never fetch the service list. `useService` returns `undefined` before the first
  snapshot and `null` for a missing id. `history.ts` holds the hooks (`useHistory`, `useHistories`, `useServerStart`) over `lib/history.ts`.
- `shell/` — `AppShell`, top bar, fleet bar, status line, `mood.ts`, boot, theme and search.
  `gate.ts` serves both `AppShell` and `/login`. It keeps the app up on a failed refetch;
  first-read errors go to `SessionError.tsx` or `SetupError.tsx` via `setupError`.
- `pages/` — one component per route (`router.tsx`), with config styles in `config.css`.
  `components/` — `configModel` (form data and errors), `configDraft` (the Config page's draft policy: reducer,
  selectors, write body, 4xx mapping; 422 `issues` → field keys), `argv` (commands as one quoted line) and `duration` (seconds ↔ number and unit), `ConfigFields`, `CopyServiceUrl`, `ServiceOptions` (the `choose` command's list),
  `useControl.ts` (actions, drain dialog, toasts), `ActionIcon`, `useKeys` / `actionForKey`, shared pieces (`Loading`, sprites, strips).
- `lib/` — `state.ts` (tone, `stateLabel`, `can`, groups, `dur`, `own`), `history.ts` (the one place that merges stream and REST operations, dedupes, caps, decides `capped`, and feeds `strip.ts`; `HISTORY_MAX` / `SNAPSHOT_MAX` mirror the backend's limits and a test checks them; the stream cache in `live.tsx` goes through its `fromSnapshot` / `recordOperation`), `strip.ts` (6-hour strips),
  `changes.ts` (SSE state transitions), `look.ts` (reasons and counters), `clock.ts` (server time).
  Vitest (`pnpm --dir packages/frontend test`) covers next, configModel, configDraft, argv, duration, look, history (`lib/history.test.ts`), session, gate and strip.
- `pixel/` — `wordmark.js`, `hestia.js` (ports of `docs/design/*.js`: keep in step), `walker.js` (Hestia turned) and `serviceName.js` (pixel letters for ids; ports of `docs/design/effects/{walker,name}.js` on branch `design/effects`), `Sprite`, `Loader`,
  `Wordmark`, `EmptyState`, `usePeek.ts` (peek hooks), `cells.ts`. `ui/` — `useDialog` (pixel confirm box), `useToast` (hooks sit in `dialogContext.ts` / `toastContext.ts`: Oxlint's `react/only-export-components` keeps component files to components), `Icon`,
  `motion.ts` (live reduced-motion preference).
- `styles/ui.css` is the prototype's CSS with its class names: port a view's markup from the prototype
  and keep its classes; Tailwind utilities only for glue.
- Actions are disabled unless `useConnection() === 'live'`. API text is rendered as text, never as HTML.
- Auth: route API 401 handling through `sessionGuard` / `endsSession` in `api/query.ts` and guard
  async results with `sessionEpoch`. Leave cache `onError` hooks out of session handling. Pass abort
  signals on session and health reads. `endSession` cancels the session read before `dropSession`
  clears protected state. The session GET handles its own 401. `useLogin` keeps the key out of
  mutation caches and waits for pending sign-out. Redirects use `safeNext()`.
  Look up service ids with `own()` / `Object.hasOwn`.
- `packages/e2e/tests/` contains the Playwright specs and fixtures. The harness starts the
  gateway with the built dashboard, a temporary registry and a fake upstream. It runs the
  venv's `hestia` directly (global setup syncs it once) and uses `setpriv --pdeathsig`
  where available. Global setup also removes temp homes of dead workers.
  `development.spec.ts` runs on React's development build (`build:dev` → `packages/e2e/.web-dev`) and fails on any
  console error. It uses the `everything` service, which has every option that shows on the service page: a new
  feature with its own panel or state joins it there, as well as having a service of its own.

## Invariants

- **Never buffer proxied bodies** (`services/proxy_stream.py`). No
  `BaseHTTPMiddleware` anywhere — it breaks streaming. Write pure ASGI middleware if needed.
- **Every admitted proxy request holds a lifecycle `Lease` released exactly once**,
  however it ends (success, upstream error, client disconnect, a response body never
  iterated). `ProxyResponse.__call__` owns it from grant to release; idle stop trusts
  this. Never read the request body before admission. Websockets
  (`services/proxy_socket.py`, `ProxySocket`) hold theirs until either side closes.
- **Close upstream responses inside a shielded cancel scope** — on client
  disconnect the relay runs in a cancelled scope.
- **Cancel request tasks through their AnyIO scopes** (`serve_listeners`). Raw
  `Task.cancel()` from outside the request can bypass a shielded upstream close.
- **Drain management before ending the proxy lifespan.** Forced shutdown sets
  `Runtime.closing` before cancelling requests and still runs lifespan cleanup.
- **Keep the final config conflict and busy checks, rename and runtime swap in
  one synchronous step.** Staging and directory fsync run off the event loop.
- **No secrets in `hestia.yml`** or anything the API writes to it; secrets come from env.
- **No module-level singletons** — state hangs off `Runtime` on `app.state`.
- The upstream `httpx.AsyncClient` uses `trust_env=False` (don't route through env proxies).

- **A stop that cancels a start (D42) is the running operation at once** and awaits the
  start's task first, so nothing the cancelled start still does may move the state.

## Commits

- No AI attribution: no `Co-Authored-By`, `Claude-Session` or similar trailers.
- Few, substantial commits: one per coherent piece of work (a phase, a feature).
  No follow-up commits for small fixes, tracker hashes or typos — fold them into
  the next real commit, or amend before pushing.
- Imperative subject, body lists what changed.

## Gotchas

- `httpx.MockTransport` and `httpx.Response(text=/json=)` pre-read bodies, so
  streaming can't be tested with them; use `tests/fake_upstream.py` (`FakeUpstream`, `Stream`).
- `make_client` (conftest) reaches both apps: `/api/...` goes to the management app with the
  test API key added; use `admin_client(app)` to test auth itself.
- FastAPI ≥0.162 includes routers lazily: list routes with `fastapi.routing.iter_route_contexts`.
- `tests/command_service.py` (`Marker`): a `command` service run by real tiny shell
  commands around a marker file; use it for lifecycle tests through the app.
- `httpx.ASGITransport` buffers the full response — streaming/disconnect behavior
  is only tested for real in the `test_*_live.py` files. Websockets too
  (`test_websocket_live.py`, real uvicorn on both hops). uvicorn reports a client
  that dropped without a close frame as 1005, not 1006, and logs "returned without
  completing handshake" after every denial response.
- `test_serve_live.py` runs signal cases in `tests/serve_child.py`. The child patches
  `uvicorn.Server.startup` (bound ports) and `HttpToolsProtocol._start_asgi_task`
  (pending-request case), so check it on uvicorn upgrades.
- ruamel can move inline comments on `<<:` or anchor lines during round trips.
- Manual live checks against remote hosts: reach Hestia via a non-loopback address
  (e.g. the tailnet IP). Some networks drop requests with `X-Forwarded-For: 127.0.0.1`
  and the upstream just looks like it disconnected (`RemoteProtocolError` → 502).
- httpx adds its own `Connection: keep-alive` on the upstream hop; that's expected.
- Dashboard (`packages/frontend/`): React, react-router 8 (import `RouterProvider`
  from `react-router/dom`), TanStack Query, Tailwind 4 with only the design tokens
  (`src/app.css`; the default palette is removed).
  `src/api/schema.d.ts` is generated — never edit it.
- TypeScript stays on 6: openapi-typescript needs the TS compiler API, which 7 (the
  native port) lacks.
- Vite's dev proxy uses the object form with `changeOrigin: false`, never the string
  shorthand (`'/api': url`), which rewrites `Host` to the target: the management
  origin check compares `Origin` with `Host`, so every login and mutation would 403.
- Only one Vite dev server per project at a time (Vite 8 takes a lock).
- Dashboard end-to-end tests need permission to bind loopback sockets, including when run in a sandbox.
- An effect must return nothing or a cleanup function: write `useEffect(() => { scrollTo(0, 0) })`
  with braces, since `scrollTo()` returns a Promise in current Chromium ("destroy is not a function").
- Cache-only queries (filled by the stream) use `queryFn: skipToken`, not `enabled: false`.
- `client.ts` looks up `fetch` per call. API tests that use relative URLs need the
  `vi.hoisted` `Request` patch before openapi-fetch captures Node's constructor.
- Image: root `Dockerfile` (targets `runtime`, `ansible`); `deploy/` holds the Compose
  file and the deployment guide. The web stage installs pnpm from `packageManager` with
  npm (Node 25+ has no corepack). CI's `image` job builds both targets and smoke-tests one.
- Use `just build` to bake the dashboard into the wheel. A bare `uv build` packages
  whatever is already in `web/`.
  The wheel is built from the sdist, so package metadata can't point outside
  `packages/backend` (hence its own `README.md`).
