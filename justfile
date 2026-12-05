# Hestia task menu. `just` lists recipes.

backend := "packages/backend"

default:
    @just --list

# Proxy on :8080 + management on :8081, restarted on code changes (reads ./hestia.yml)
dev:
    uv run --project {{backend}} watchfiles --filter python "hestia serve" {{backend}}/src

# Run the gateway as in production
serve:
    uv run --project {{backend}} hestia serve

# Validate hestia.yml
check:
    uv run --project {{backend}} hestia check

# Backend tests; extra args go to pytest
test *args:
    cd {{backend}} && uv run pytest {{args}}

# Lint + format check (what CI runs)
lint:
    cd {{backend}} && uv run ruff check . && uv run ruff format --check .

# Auto-fix lint and format
fmt:
    cd {{backend}} && uv run ruff check --fix . && uv run ruff format .

# Export the management API schema
openapi:
    uv run --project {{backend}} hestia openapi --output {{backend}}/openapi.json

# Check that the committed management API schema is current
openapi-check:
    uv run --project {{backend}} hestia openapi --check --output {{backend}}/openapi.json
