# Hestia

On-demand service gateway for home labs: proxies `/services/<id>/...` to any HTTP
service on the tailnet; phase 2 adds wake-on-request and sleep-when-idle via drivers
(`none`, `command`). Generic — Ollama/ComfyUI are test references, not the purpose.
Glossary: `CONTEXT.md`. Plan: `docs/redesign-plan.md`. Work items:
`docs/TRACKER.md` — tick the item (with commit hash) in the same commit as the work.
Previous implementations: `Hestia-Legacy-v2` on GitHub, older generation cloned at `../Hestia-Legacy` (archives — don't port code from it
without checking the plan's "dropped" list).

## Commands

`just` lists them. Common: `just dev` (gateway: proxy :8080 + management :8081, restarted on
code changes via watchfiles, plus the Vite dev server; `just dev-api` is the gateway alone), `just test [-k x]`, `just openapi` (regenerate
`packages/backend/openapi.json` and the dashboard's types after changing management
routes; a test fails if the schema is stale, CI also checks the types), `just lint`
(backend + dashboard), `just fmt`, `just check` (validate `hestia.yml`), `just web`
(dashboard dev server alone; it reads `HESTIA_ADMIN_PORT`/`HESTIA_ADMIN_URL` from the root `.env`), `just web-build`, `just e2e`
(dashboard end-to-end tests after `pnpm install` and `pnpm exec playwright install chromium`).
Backend venv lives in `packages/backend/.venv`; run Python via
`uv run --project packages/backend ...` or from inside `packages/backend`.
Dashboard: pnpm workspace at the root; run its scripts with `pnpm --dir packages/frontend <script>`.

## Layout (`packages/backend/src/hestia/`)

- `api/` — thin routers. Map domain errors to HTTP; no logic.
- `services/` — logic, flat `<area>_<thing>.py` files.
- `core/` — settings, logging.
- `main.py` — `create_app(settings, registry, transport)` returns the proxy app (owns the
  lifespan); the management app (`/api`, own port, API key) is `app.state.admin`, same `Runtime`.
  The last two args are test injection points.
- `web/` — the built dashboard (gitignored; `just web-build` writes it). `api/web.py`:
  the management listener serves it after the API routes with an SPA fallback.
  `HESTIA_WEB_DIR` overrides the package directory.
- Tests in `packages/backend/tests/`: `test_<module>.py` unit,
  `test_<x>_integration.py` through the ASGI app, `test_*_live.py` through real uvicorn.

## Dashboard (`packages/frontend/src/`)

Spec: `docs/design/README.md`; reference: `docs/design/prototype.html`.
- `api/` — `client.ts` (typed `api`, `unwrap()` → data or `ApiError` with `kind`), `query.ts`
  (`queryClient`, `keys`), `session.ts`, `queries.ts` (config, metrics), `live.tsx`: the SSE stream,
  sole writer of the service list and recent operations. Pages read `useServices`, `useService`,
  `useOperations`, `useConnection`, `useNow`, `idleNow`; they never fetch the service list.
- `shell/` — `AppShell` (auth gate → `/login?next=`), top bar, fleet bar, status line with Hestia's mood
  and bubble, boot screen (`useBooted`), theme, search (`useSearch`).
- `pages/` — one component per route (`router.tsx`). `lib/state.ts` — tone, label, `can`, groups, `dur`, `own`.
  `lib/strip.ts` — the 6-hour strip from operations (pure; unit tests: `pnpm --dir packages/frontend test`, vitest).
  `lib/changes.ts` — state transitions seen on the stream (wake/sleep fx, waking elapsed). `api/history.ts` —
  per-service history (`GET .../operations` merged with the stream). `components/` — `useControl` (start/stop/
  restart, drain dialog, toasts), `useKeys` (page keys), shared pixel pieces (sprite, strip, idle, event).
- `pixel/` — `wordmark.js`, `hestia.js` (ports of `docs/design/*.js`: keep in step), `Sprite`, `Loader`,
  `Wordmark`, `EmptyState`, `usePeek`. `ui/` — `useDialog` (pixel confirm box), `useToast`, `Icon`.
- `styles/ui.css` is the prototype's CSS with its class names: port a view's markup from the prototype
  and keep its classes; Tailwind utilities only for glue.
- Actions are disabled unless `useConnection() === 'live'`. API text is rendered as text, never as HTML.
- Auth: `useLogin` is not a TanStack mutation (those keep the key in the cache). Losing the session goes
  through `endSession()` (`api/query.ts`), which drops every protected query. Post-login redirects use
  `safeNext()` (`lib/next.ts`). Look service ids up with `own()` / `Object.hasOwn`, never `obj[id]`.
- `packages/e2e/tests/` contains the Playwright specs and fixtures. The harness starts the
  gateway with the built dashboard, a temporary registry and a fake upstream. It runs the venv's
  `hestia` directly (global setup syncs it once) under `setpriv --pdeathsig`, so a killed worker
  leaves no server behind; global setup also removes temp homes of dead workers.

## Invariants

- **Never buffer proxied bodies** (`services/proxy_stream.py`). No
  `BaseHTTPMiddleware` anywhere — it breaks streaming. Write pure ASGI middleware if needed.
- **Every admitted proxy request holds a lifecycle `Lease` released exactly once**,
  however it ends (success, upstream error, client disconnect, a response body never
  iterated). `ProxyResponse.__call__` owns it from grant to release; idle stop trusts
  this. Never read the request body before admission.
- **Close upstream responses inside a shielded cancel scope** — on client
  disconnect the relay runs in a cancelled scope.
- **No secrets in `hestia.yml`** or anything the API writes to it; secrets come from env.
- **No module-level singletons** — state hangs off `Runtime` on `app.state`.
- The upstream `httpx.AsyncClient` uses `trust_env=False` (don't route through env proxies).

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
  is only tested for real in the `test_*_live.py` files.
- Manual live checks against remote hosts: reach Hestia via a non-loopback address
  (e.g. the tailnet IP). Some networks drop requests with `X-Forwarded-For: 127.0.0.1`
  and the upstream just looks like it disconnected (`RemoteProtocolError` → 502).
- httpx adds its own `Connection: keep-alive` on the upstream hop; that's expected.
- Dashboard (`packages/frontend/`): React, react-router 8 (import `RouterProvider`
  from `react-router/dom`), TanStack Query, Tailwind 4 with only the design tokens
  (`src/app.css`; the default palette is removed). Design spec: `docs/design/README.md`.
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
- `just build` builds the dashboard, then the wheel: a bare `uv build` silently ships no `web/`.
  The wheel is built from the sdist, so package metadata can't point outside
  `packages/backend` (hence its own `README.md`).
