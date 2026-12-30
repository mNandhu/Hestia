# Hestia

On-demand service gateway for home labs. One stable address on the tailnet in front
of any HTTP service: Hestia proxies requests to it, starts it when a request
arrives (a command over SSH, a Docker container, a local process or an HTTP
request, waking its machine first if needed), and stops it when idle.

```
client ──► hestia:8080/services/ollama/api/chat ──► http://<ollama-host>:11434/api/chat
```

> This is a rebuild. Previous implementations are archived (`Hestia-Legacy-v2`, `Hestia-Legacy`)
> (archive only). See `docs/redesign-plan.md` for why and what changes.

## Status

The gateway includes a streaming proxy (HTTP and websockets), wake/sleep lifecycle
and management API.
The dashboard shows live service state and operation history, runs start/stop/restart
actions, and edits the service registry.

## Quick start

```bash
cp hestia.example.yml hestia.yml   # edit services
cp .env.example .env               # set HESTIA_API_KEY (openssl rand -hex 32)
pnpm install --frozen-lockfile     # dashboard dependencies (for `just dev`)
just dev                           # gateway (proxy :8080, management :8081) + dashboard dev server, with reload
curl localhost:8080/services/ollama/api/tags
```

Point clients at `http://<hestia>:8080/services/<id>` instead of the service's own
address, e.g. `OLLAMA_BASE_URL=http://hestia:8080/services/ollama`.
Hestia loads hand edits to `hestia.yml` on restart or on a successful config API
write against the current file. Saving through the dashboard applies the new
registry while the gateway is running.

## Deployment

`deploy/` runs Hestia with Docker Compose next to a Tailscale sidecar, so it joins
the tailnet as `hestia`. `deploy/README.md` covers that setup, HTTPS through
`tailscale serve`, bare-metal installs and locking down the SSH key that commands use.

## Dashboard

The management listener serves the built dashboard at `http://localhost:8081/`.
Run `pnpm install --frozen-lockfile` and `just web-build` to build it locally,
or open the Vite URL that `just dev` prints for frontend development.

For dashboard end-to-end tests, install Chromium with
`pnpm --dir packages/e2e exec playwright install chromium` and run `just e2e`.

- `HESTIA_API_KEY` (required) is the key you sign in with; `hestia serve` won't start without it.
- `HESTIA_ADMIN_PORT` or `serve --admin-port` sets the management port (default `8081`).
- `HESTIA_TRUSTED_PROXIES` lists the reverse proxies (IPs or CIDRs, comma-separated; default
  none) whose `X-Forwarded-*` headers the proxy keeps and extends. For any other peer those
  headers are ignored and the upstream gets the peer's address, scheme and `Host`. Set it
  when a TLS terminator or another proxy sits in front of the proxy port. An invalid
  value stops `hestia serve` at startup.
- `HESTIA_WEB_DIR` overrides the dashboard directory, which defaults to `web/` inside
  the installed `hestia` package. Relative paths resolve against `HESTIA_HOME`.

## Layout

```
packages/backend/   FastAPI app (Python, uv)
packages/frontend/  dashboard (React, Vite)
packages/e2e/       browser tests (Playwright)
deploy/             Compose + Tailscale sidecar, deployment guide (Dockerfile at the root)
docs/               plans and decisions
CONTEXT.md          glossary — the names used in code
CLAUDE.md           commands, invariants, gotchas
```

## Commands

`just` lists all recipes.

- `just dev`, `just dev-api`, `just web` run both dev servers, the gateway alone,
  or the dashboard alone.
- `just image [ansible]` builds the container image.
- `just serve` runs the gateway. `just web-build` builds the dashboard and
  `just build` builds the wheel with it included.
- `just check` validates the registry. `just test` runs backend tests and
  `just e2e` runs browser tests.
- `just lint` checks backend and dashboard. `just fmt` formats the backend.
  `just openapi` regenerates the API schema and dashboard types.
