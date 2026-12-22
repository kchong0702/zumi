FROM rust:1.100.1-slim-bookworm AS agent-runtime-build

COPY --from=ghcr.io/astral-sh/uv:python3.13-bookworm-slim /usr/local/bin/uv /usr/local/bin/uv

ENV SQLX_OFFLINE=true

WORKDIR /src

COPY Cargo.toml Cargo.lock rust-toolchain.toml ./

COPY apps/channel-service ./apps/channel-service

COPY apps/zumi-api ./apps/zumi-api

COPY lib/keycloak-auth ./lib/keycloak-auth

COPY lib/telemetry ./lib/telemetry

COPY lib/agent-runtime ./lib/agent-runtime

RUN uv build --wheel --out-dir /dist lib/agent-runtime

FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS harness-build

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

COPY pyproject.toml uv.lock ./

COPY apps/harness/pyproject.toml ./apps/harness/

COPY lib/z0-guardrail ./lib/z0-guardrail

COPY lib/agent-runtime/pyproject.toml ./lib/agent-runtime/

COPY --from=agent-runtime-build /dist /dist

RUN uv sync --frozen --no-dev --package harness --no-install-package agent-runtime \
    && uv pip install --no-deps /dist/agent_runtime-*.whl

COPY apps/harness ./apps/harness

FROM node:24-bookworm-slim AS harness-mathjax

WORKDIR /workspace

COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./

COPY lib/mathjax-check ./lib/mathjax-check

RUN npm install --global pnpm@11.15.1 \
    && pnpm --filter @zumi/mathjax-check deploy --legacy --prod --ignore-scripts /mathjax

FROM python:3.13-slim-bookworm AS harness

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    ZUMI_HARNESS_APP__HOST=0.0.0.0 \
    ZUMI_HARNESS_APP__PORT=8000 \
    ZUMI_HARNESS_APP__URL=http://127.0.0.1:8000

RUN apt-get update \
    && apt-get install --yes --no-install-recommends git git-lfs \
    && rm -rf /var/lib/apt/lists/*

COPY --from=harness-build /app/.venv /app/.venv

COPY --from=harness-build /app/apps/harness /app/apps/harness

COPY --from=harness-build /app/lib/z0-guardrail /app/lib/z0-guardrail

COPY --from=harness-mathjax /usr/local/bin/node /usr/local/bin/node

COPY --from=harness-mathjax /mathjax /app/lib/mathjax-check

RUN useradd --create-home --uid 10001 zumi

USER zumi
WORKDIR /app/apps/harness

EXPOSE 8000

CMD ["python", "-m", "src.main"]
