# Getting started

The channel service needs Postgres for `agent_runs`, Keycloak to check and exchange tokens, the Zumi API for the user's settings, and the Zumi harness to run agents. NATS JetStream, which tells it of the replies Zumi starts on its own, is optional: without `CHANNEL_SERVICE_NATS__URL` those replies don't reach an open app live. Read [the architecture overview](../architecture/overview.md) for what it does. It needs the Rust toolchain that the root `rust-toolchain.toml` pins, which rustup installs on first use.

## Locally

1. From the repository root, run `pnpm run bootstrap` once. It copies `apps/channel-service/.env.example` to `apps/channel-service/.env`, which holds the development secret of the `zumi-channel` client, the database URL, `CHANNEL_SERVICE_DATABASE__URL`, the allowed origins with the Tauri dev server's `http://localhost:1420` added, and the NATS URL, `CHANNEL_SERVICE_NATS__URL`. Set `CHANNEL_SERVICE_NATS__CREDENTIALS` to the path of a `.creds` file for a server that asks for one, such as Synadia Cloud. An `.env` made before one of those lines existed needs it copied from `.env.example`.
2. Run `pnpm run infra:up`. It starts the collector, Postgres on `127.0.0.1:5433` (`POSTGRES_HOST_PORT`), NATS with JetStream on `127.0.0.1:4222` (`NATS_HOST_PORT`) and Keycloak on `http://localhost:8180`. Postgres creates the `channel` schema the first time its volume is made. When `POSTGRES_HOST_PORT` differs, set `CHANNEL_SERVICE_DATABASE__URL` in `.env`.
3. Run `pnpm exec nx run channel-service:migrate`. It runs `cargo run -p channel-service migrate`, which creates the `channel` schema when missing and applies the embedded migrations, keeping their versions in `channel._sqlx_migrations`. Run it again after you pull a new migration. To revert the newest migration, run `cargo sqlx migrate revert --database-url "$CHANNEL_SERVICE_DATABASE__URL?options=-csearch_path%3Dchannel"`.
4. Start the harness on `http://127.0.0.1:8300` (`[harness] url`) and the Zumi API on `http://127.0.0.1:8500` (`[zumi_api] url`). Without the Zumi API no run starts.
5. Run `pnpm exec nx run channel-service:dev`. The server listens on `127.0.0.1:8400`. `GET /health` answers `{"status":"ok","version":...}`, and the app connects to `ws://127.0.0.1:8400/ws`.

To try the socket without the app, get an app token the way the app does: sign in to `zumi-app` in a browser with PKCE and send the code to the Zumi API's `POST /api/auth/session`, which answers it as `accessToken`. Then connect with any WebSocket client, send `Authorization: Bearer <token>`, and send `{"type":"message","id":"<uuid>","content":[{"type":"text","text":"Hi"}],"threadId":"<uuid>","mode":"normal"}`, where `threadId` is the `id` the Zumi API's `POST /api/threads` answers to `{"kind":"general"}`.

## In Docker Compose

`docker-compose.yaml` runs the service under the `apps` profile, and the root `docker-compose.yaml` includes it. It points `CHANNEL_SERVICE_DATABASE__URL` at `postgres:5432` with the root `POSTGRES_*` variables, reaches Keycloak at `keycloak:8080` (`CHANNEL_SERVICE_AUTH__URL`) while the issuer stays `http://localhost:8180/realms/zumi` (`[auth] public_url`), takes the client secret from `apps/channel-service/.env`, which must match the root `KEYCLOAK_CHANNEL_CLIENT_SECRET`, calls the Zumi API at `zumi-api:8000` (`CHANNEL_SERVICE_ZUMI_API__URL`), reads NATS at `nats:4222` (`CHANNEL_SERVICE_NATS__URL`), and sends traces to `otel-collector:4318` (`OTLP_ENDPOINT`) when tracing is on. It listens on `127.0.0.1:8400` (`CHANNEL_HOST_PORT`). The image is built with cargo-chef, so dependencies stay cached until `Cargo.lock` changes, and runs on distroless `cc` as `nonroot`. Build it with `pnpm exec nx run channel-service:build`.

The one-shot `channel-service-migrate` service runs the same image with `migrate` once Postgres is healthy. `channel-service` starts only after it exits successfully and Keycloak is healthy, so `docker compose --profile apps up` applies new migrations before every start.

The service calls the harness at `CHANNEL_HARNESS_URL`, `http://harness:8000` by default, the name of the harness app's compose service. This repository's compose project doesn't run the harness yet, so set `CHANNEL_HARNESS_URL` in the root `.env`, such as `http://host.docker.internal:8300` for a harness started on the host.

## Migrations

To change a table, install the CLI once with `cargo install sqlx-cli --version 0.9.1 --locked --no-default-features --features rustls,postgres`, then run `cargo sqlx migrate add <name>` in `apps/channel-service`, and write the SQL in the two files it creates. Name tables without a schema: the connection's `search_path` picks it. `sqlx::migrate!` embeds the files in the binary, and `build.rs` rebuilds it when they change, so a rebuilt image carries them.

The compiler checks every query against the answers saved in `.sqlx/`, so a build needs no database. After you change a query or a table, run `pnpm exec nx run channel-service:prepare` and commit `.sqlx/`. It migrates your development database, then asks it about each query.

The `Migrations` GitHub workflow applies the migrations to a fresh Postgres, reverts them, applies them again and checks that `.sqlx/` matches the queries.

## Checks

From the root, `pnpm exec nx run-many -t lint format:check test -p channel-service` runs:

- `lint`: `cargo clippy -p channel-service --all-targets -- -D warnings`, with the workspace's `clippy::pedantic` lints.
- `format:check`: `cargo fmt --check`. `format` runs `cargo fmt`.
- `test`: `cargo test -p channel-service`, on the database in `CHANNEL_SERVICE_DATABASE__URL` unless `DATABASE_URL` names another, and the NATS server in `CHANNEL_SERVICE_NATS__URL` unless `NATS_URL` does.

Tests need no Keycloak, Zumi API or harness. They sign tokens with RSA keys of their own and serve the realm's discovery document, keys and token endpoint from a fake Keycloak, answer the settings and always-allowed routes from a fake Zumi API, and script a fake harness. All three are axum servers on `127.0.0.1:0`, in `tests/integration/common/`. The tests need Postgres: `#[sqlx::test]` reads `DATABASE_URL` from the environment, creates a database per test, named `_sqlx_test_*`, and drops the previous run's databases when the next run starts. The tests of `started_runs` need a NATS server with JetStream, which `NATS_URL` names; each makes a stream of its own there and deletes it.

```bash
DATABASE_URL=postgresql://zumi:zumi@127.0.0.1:5433/zumi NATS_URL=nats://127.0.0.1:4222 cargo test -p channel-service
```
