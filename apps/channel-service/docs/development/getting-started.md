# Getting started

The channel service needs Postgres for `agent_runs`, Keycloak to check and exchange tokens, and the Zumi harness to run agents. Read [the architecture overview](../architecture/overview.md) for what it does. It needs the Rust toolchain that the root `rust-toolchain.toml` pins, which rustup installs on first use.

## Locally

1. From the repository root, run `pnpm run bootstrap` once. It copies `apps/channel-service/.env.example` to `apps/channel-service/.env`, which holds the development secret of the `zumi-channel` client and the database URL, `CHANNEL_SERVICE_DATABASE__URL`.
2. Run `pnpm run infra:up`. It starts the collector, Postgres on `127.0.0.1:5433` (`POSTGRES_HOST_PORT`) and Keycloak on `http://localhost:8180`. Postgres creates the `channel` schema the first time its volume is made. When `POSTGRES_HOST_PORT` differs, set `CHANNEL_SERVICE_DATABASE__URL` in `.env`.
3. Start the harness on `http://127.0.0.1:8300` (`[harness] url`).
4. Run `pnpm exec nx run channel-service:dev`. The server listens on `127.0.0.1:8400`. `GET /health` answers `{"status":"ok","version":...}`, and the app connects to `ws://127.0.0.1:8400/ws`.

To try the socket without the app, get an app token the way the app does: sign in to `zumi-app` in a browser with PKCE and send the code to the Zumi API's `POST /api/auth/session`, which answers it as `accessToken`. Then connect with any WebSocket client, send `Authorization: Bearer <token>`, and send `{"type":"message","id":"<uuid>","text":"Hi"}`.

## In Docker Compose

`docker-compose.yaml` runs the service under the `apps` profile, and the root `docker-compose.yaml` includes it. It points `CHANNEL_SERVICE_DATABASE__URL` at `postgres:5432` with the root `POSTGRES_*` variables, reaches Keycloak at `keycloak:8080` (`CHANNEL_SERVICE_AUTH__URL`) while the issuer stays `http://localhost:8180/realms/zumi` (`[auth] public_url`), takes the client secret from `apps/channel-service/.env`, which must match the root `KEYCLOAK_CHANNEL_CLIENT_SECRET`, and sends traces to `otel-collector:4318` (`OTLP_ENDPOINT`) when tracing is on. It listens on `127.0.0.1:8400` (`CHANNEL_HOST_PORT`). The image is built with cargo-chef, so dependencies stay cached until `Cargo.lock` changes, and runs on distroless `cc` as `nonroot`. Build it with `pnpm exec nx run channel-service:build`.

The service calls the harness at `CHANNEL_HARNESS_URL`, `http://harness:8000` by default, the name of the harness app's compose service. This repository's compose project doesn't run the harness yet, so set `CHANNEL_HARNESS_URL` in the root `.env`, such as `http://host.docker.internal:8300` for a harness started on the host.

## Checks

From the root, `pnpm exec nx run-many -t lint format:check test -p channel-service` runs:

- `lint`: `cargo clippy -p channel-service --all-targets -- -D warnings`, with the workspace's `clippy::pedantic` lints.
- `format:check`: `cargo fmt --check`. `format` runs `cargo fmt`.
- `test`: `cargo test -p channel-service`, on the database in `CHANNEL_SERVICE_DATABASE__URL` unless `DATABASE_URL` names another.

Tests need no Keycloak or harness. They sign tokens with RSA keys of their own and serve the realm's discovery document, keys and token endpoint from a fake Keycloak, and script a fake harness. Both are axum servers on `127.0.0.1:0`, in `tests/integration/common/`. The tests need Postgres: `#[sqlx::test]` reads `DATABASE_URL` from the environment, creates a database per test, named `_sqlx_test_*`, and drops the previous run's databases when the next run starts.

```bash
DATABASE_URL=postgresql://zumi:zumi@127.0.0.1:5433/zumi cargo test -p channel-service
```
