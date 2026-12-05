# Hestia task menu. `just` lists recipes.

backend := "packages/backend"
frontend := "packages/frontend"

default:
    @just --list

# Gateway (restarted on Python changes) + dashboard dev server (Vite); Ctrl-C stops both
dev:
    #!/usr/bin/env bash
    set -euo pipefail -m  # -m: jobs get their own process groups, out of reach of the terminal's Ctrl-C
    uv sync --project {{backend}} --quiet
    bin={{backend}}/.venv/bin
    # watchfiles keeps waiting for a code change when the gateway exits: catch a missing key before starting.
    $bin/python -c 'import sys; from hestia.core.config import Settings; e = Settings().api_key_error(); e and sys.exit(f"hestia: {e}")'
    # One signal each: the gateway gets it from watchfiles only (twice forces it), Vite's group directly.
    $bin/watchfiles --filter python "$bin/hestia serve" {{backend}}/src & api=$!
    pnpm --dir {{frontend}} dev & web=$!
    # If watchfiles is already gone, its gateway is still in its group: stop that.
    trap 'status=$?; kill -INT $api 2>/dev/null || kill -- -$api 2>/dev/null || true; kill -- -$web 2>/dev/null || true; wait || true; exit $status' EXIT
    wait -n

# Gateway only: proxy on :8080 + management on :8081, restarted on code changes (reads ./hestia.yml)
dev-api:
    uv run --project {{backend}} watchfiles --filter python "hestia serve" {{backend}}/src

# Dashboard dev server (Vite) only; proxies /api to the management port (HESTIA_ADMIN_PORT in .env)
web:
    pnpm --dir {{frontend}} dev

# Build the dashboard into the backend package (src/hestia/web)
web-build:
    pnpm --dir {{frontend}} build

# Build the wheel with the dashboard in it (packages/backend/dist)
build: web-build
    cd {{backend}} && uv build

# Run the gateway as in production
serve:
    uv run --project {{backend}} hestia serve

# Validate hestia.yml
check:
    uv run --project {{backend}} hestia check

# Backend tests; extra args go to pytest
test *args:
    cd {{backend}} && uv run pytest {{args}}

# Dashboard end-to-end tests against a local gateway (requires Playwright Chromium)
e2e *args:
    pnpm --dir packages/e2e test {{args}}

# Lint + format check, backend and dashboard (what CI runs)
lint:
    cd {{backend}} && uv run ruff check . && uv run ruff format --check .
    pnpm --dir {{frontend}} lint
    pnpm --dir {{frontend}} typecheck

# Auto-fix lint and format
fmt:
    cd {{backend}} && uv run ruff check --fix . && uv run ruff format .

# Export the management API schema and regenerate the dashboard's types from it
openapi:
    uv run --project {{backend}} hestia openapi --output {{backend}}/openapi.json
    pnpm --dir {{frontend}} gen

# Check that the committed schema and dashboard types are current
openapi-check:
    uv run --project {{backend}} hestia openapi --check --output {{backend}}/openapi.json
    pnpm --dir {{frontend}} gen:check
