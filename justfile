# Hestia task menu. `just` lists recipes.

backend := "packages/backend"
frontend := "packages/frontend"

default:
    @just --list

# Proxy on :8080 + management on :8081, restarted on code changes (reads ./hestia.yml)
dev:
    uv run --project {{backend}} watchfiles --filter python "hestia serve" {{backend}}/src

# Dashboard dev server (Vite); proxies /api to the management port of `just dev`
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
