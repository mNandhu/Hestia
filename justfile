# Hestia task menu. `just` lists recipes.

backend := "packages/backend"
frontend := "packages/frontend"

default:
    @just --list

# Turn on the pre-commit hook for this clone (Ruff on staged Python)
hooks:
    git config core.hooksPath .githooks

# Gateway (restarted on Python changes) + dashboard dev server (Vite); Ctrl-C stops both
dev: (_dev "web")

# Gateway only: proxy on :8080 + management on :8081, restarted on code changes (reads ./hestia.yml)
dev-api: (_dev "api")

_dev-preflight:
    uv sync --project {{backend}} --quiet
    {{backend}}/.venv/bin/python -c 'import sys; from hestia.core.config import Settings; e = Settings().api_key_error(); e and sys.exit(f"hestia: {e}")'
    {{backend}}/.venv/bin/hestia check

_dev mode: _dev-preflight
    #!/usr/bin/env bash
    set -euo pipefail -m  # -m: jobs get their own process groups, out of reach of the terminal's Ctrl-C
    bin={{backend}}/.venv/bin
    cleanup() {
        local status=$?
        if [[ -n ${api:-} ]]; then kill -INT "$api" 2>/dev/null || true; fi
        if [[ -n ${web:-} ]]; then kill -- "-$web" 2>/dev/null || true; fi
        wait || true
        exit "$status"
    }
    trap cleanup EXIT
    "$bin/python" - "$bin/hestia" {{backend}}/src <<'PY' &
    import signal
    import subprocess
    import sys

    from watchfiles import PythonFilter, watch

    def start():
        return subprocess.Popen([sys.argv[1], "serve"], start_new_session=True)

    def stop(process):
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    signal.signal(signal.SIGTERM, signal.default_int_handler)
    gateway = start()
    initial = True
    try:
        for changes in watch(
            sys.argv[2], watch_filter=PythonFilter(), rust_timeout=250, yield_on_timeout=True
        ):
            status = gateway.poll()
            # After a source-triggered reload, leave the watcher up so a subsequent edit can recover.
            if initial and status is not None:
                sys.exit(status if status > 0 else 1)
            if changes:
                stop(gateway)
                gateway = start()
                initial = False
    except KeyboardInterrupt:
        pass
    finally:
        stop(gateway)
    PY
    api=$!
    if [[ {{mode}} == web ]]; then
        pnpm --dir {{frontend}} dev & web=$!
        wait -n
    else
        wait "$api"
    fi

# Dashboard dev server (Vite) only; proxies /api to the management port (HESTIA_ADMIN_PORT in .env)
web:
    pnpm --dir {{frontend}} dev

# Build the dashboard into the backend package (src/hestia/web)
web-build:
    pnpm --dir {{frontend}} build

# Build the wheel with the dashboard in it (packages/backend/dist)
build: web-build
    cd {{backend}} && uv build

# Container image: runtime (tagged hestia:latest) or ansible (hestia:ansible); see deploy/README.md
image target="runtime":
    docker build --target {{target}} -t hestia:{{ if target == "runtime" { "latest" } else { target } }} .

# Run the gateway as in production; extra args go to `hestia serve` (--host, --port, --admin-port)
serve *args:
    uv run --project {{backend}} hestia serve {{args}}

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
