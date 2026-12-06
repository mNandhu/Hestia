# Hestia image. Targets:
#   runtime (default)  gateway + openssh-client
#   ansible            runtime + ansible-core (for `ansible-playbook` commands)
# Build: docker build -t hestia .   /   docker build --target ansible -t hestia:ansible .
# `runtime` stays the last stage: it's what a build without --target produces.
# Compose setup and runtime notes: deploy/README.md.

ARG PYTHON_VERSION=3.12

# --- Dashboard ---------------------------------------------------------------
FROM node:26-slim AS web
WORKDIR /src
# --frozen-lockfile checks every workspace importer, even under --filter.
COPY package.json pnpm-workspace.yaml pnpm-lock.yaml ./
# Node 25+ ships without corepack: install the pnpm that `packageManager` names.
RUN npm install --global --no-fund --no-audit "$(node -p 'require("./package.json").packageManager')"
COPY packages/frontend/package.json packages/frontend/
COPY packages/e2e/package.json packages/e2e/
RUN --mount=type=cache,id=pnpm,target=/root/.local/share/pnpm/store \
    pnpm install --frozen-lockfile --filter @hestia/frontend
COPY packages/frontend/ packages/frontend/
# Writes packages/backend/src/hestia/web (vite.config.ts outDir).
RUN pnpm --dir packages/frontend build

# --- Python environment ------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS build
# uv_build is pinned below 0.12 in pyproject.toml; keep uv on the same line.
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0 \
    UV_PROJECT_ENVIRONMENT=/opt/hestia
WORKDIR /src
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=packages/backend/uv.lock,target=uv.lock \
    --mount=type=bind,source=packages/backend/pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project --no-editable
COPY packages/backend/pyproject.toml packages/backend/uv.lock packages/backend/README.md ./
COPY packages/backend/src/ src/
COPY --from=web /src/packages/backend/src/hestia/web/ src/hestia/web/
# Non-editable: the package (with the dashboard) lands in /opt/hestia, so the
# runtime stage copies the environment and nothing else.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable \
 && /opt/hestia/bin/python -c "import hestia, pathlib; assert (pathlib.Path(hestia.__file__).parent / 'web' / 'index.html').is_file(), 'dashboard missing from the package'"

# --- Shared runtime base -----------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS base
# tini reaps orphaned children of start/stop commands and forwards signals to
# Hestia alone (no -g): a command running during shutdown is not killed early.
RUN apt-get update \
 && apt-get install -y --no-install-recommends openssh-client tini \
 && rm -rf /var/lib/apt/lists/*
# OpenSSH needs a passwd entry for the running UID, and a 0600 key on a bind
# mount is readable only by its owner: build with your UID/GID if not 1000.
ARG UID=1000
ARG GID=1000
RUN groupadd --gid "$GID" hestia \
 && useradd --uid "$UID" --gid "$GID" --create-home --home-dir /home/hestia --shell /usr/sbin/nologin hestia \
 && install -d -o hestia -g hestia /config
COPY deploy/ssh_config /etc/ssh/ssh_config.d/hestia.conf
COPY --from=build /opt/hestia /opt/hestia
ENV PATH=/opt/hestia/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    HOME=/home/hestia \
    HESTIA_HOME=/config \
    HESTIA_CONFIG_FILE=/config/hestia.yml
USER hestia
WORKDIR /config
EXPOSE 8080 8081
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('HESTIA_PORT', '8080')}/health\", timeout=4)"]
ENTRYPOINT ["tini", "--", "hestia"]
CMD ["serve"]

# --- Runtime + Ansible ---------------------------------------------------------
FROM base AS ansible
ARG ANSIBLE_CORE_VERSION=">=2.19,<3"
USER root
# Its own environment, so Ansible's dependencies never meet Hestia's.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=from=ghcr.io/astral-sh/uv:0.11,source=/uv,target=/bin/uv \
    UV_PYTHON_DOWNLOADS=0 UV_LINK_MODE=copy uv venv /opt/ansible \
 && UV_PYTHON_DOWNLOADS=0 UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 uv pip install --python /opt/ansible "ansible-core${ANSIBLE_CORE_VERSION}" \
 && ln -s /opt/ansible/bin/ansible* /usr/local/bin/
USER hestia

# --- Runtime (default) ---------------------------------------------------------
FROM base AS runtime
