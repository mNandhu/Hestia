# Hestia

On-demand service gateway for home labs. One stable address on the tailnet in front
of any HTTP service: Hestia proxies requests to it, starts it when a request
arrives (via a command — SSH, systemd, docker, Ansible), and stops it when idle.

```
client ──► hestia:8080/services/ollama/api/chat ──► http://<ollama-host>:11434/api/chat
```

> This is a rebuild. Previous implementations are archived (`Hestia-Legacy-v2`, `Hestia-Legacy`)
> (archive only). See `docs/redesign-plan.md` for why and what changes.

## Status

The gateway includes the service registry, streaming proxy, wake/sleep lifecycle,
and management API. The dashboard scaffold is served on the management port.
See the plan for upcoming dashboard features.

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

## Dashboard

The management listener serves the built dashboard at `http://localhost:8081/`.
Run `pnpm install --frozen-lockfile` and `just web-build` to build it locally,
or open the Vite URL that `just dev` prints for frontend development.

For dashboard end-to-end tests, install Chromium with `pnpm exec playwright install chromium` and run `just e2e`.

- `HESTIA_API_KEY` (required) is the key you sign in with; `hestia serve` won't start without it.
- `HESTIA_ADMIN_PORT` sets the management port (default `8081`).
- `HESTIA_WEB_DIR` overrides the dashboard directory, which defaults to `web/` inside
  the installed `hestia` package. Relative paths resolve against `HESTIA_HOME`.

## Layout

```
packages/backend/   FastAPI app (Python, uv)
docs/               plans and decisions
CONTEXT.md          glossary — the names used in code
CLAUDE.md           commands, invariants, gotchas
```

## Commands

`just` lists recipes: `dev`, `dev-api`, `serve`, `test`, `lint`, `fmt`.
