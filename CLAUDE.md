# Hestia

On-demand service gateway for home labs: proxies `/services/<id>/...` to any HTTP
service on the tailnet; phase 2 adds wake-on-request and sleep-when-idle via drivers
(`none`, `command`). Generic — Ollama/ComfyUI are test references, not the purpose.
Glossary: `CONTEXT.md`. Plan: `docs/redesign-plan.md`. Work items:
`docs/TRACKER.md` — tick the item (with commit hash) in the same commit as the work.
Previous implementations: `Hestia-Legacy-v2` on GitHub, older generation cloned at `../Hestia-Legacy` (archives — don't port code from it
without checking the plan's "dropped" list).

## Commands

`just` lists them. Common: `just dev` (proxy :8080 + management :8081, restarted on
code changes via watchfiles), `just test [-k x]`, `just openapi` (regenerate
`packages/backend/openapi.json` after changing management routes; a test fails if stale),
`just lint`, `just fmt`, `just check` (validate `hestia.yml`).
Backend venv lives in `packages/backend/.venv`; run Python via
`uv run --project packages/backend ...` or from inside `packages/backend`.

## Layout (`packages/backend/src/hestia/`)

- `api/` — thin routers. Map domain errors to HTTP; no logic.
- `services/` — logic, flat `<area>_<thing>.py` files.
- `core/` — settings, logging.
- `main.py` — `create_app(settings, registry, transport)` returns the proxy app (owns the
  lifespan); the management app (`/api`, own port, API key) is `app.state.admin`, same `Runtime`.
  The last two args are test injection points.
- Tests in `packages/backend/tests/`: `test_<module>.py` unit,
  `test_<x>_integration.py` through the ASGI app, `test_*_live.py` through real uvicorn.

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
- Node in non-interactive shells: nvm lazy-loader breaks; use
  `~/.nvm/versions/node/v24.15.0/bin` on PATH (frontend, phase 4).
