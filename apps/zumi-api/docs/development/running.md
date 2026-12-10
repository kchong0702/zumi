# Running the Zumi API

The Zumi API needs Keycloak to check and exchange tokens, the Zumi harness to read chat history, and Postgres for its migrations and the MCP hub's `tool_results`. Read [the architecture overview](../architecture/overview.md) for what it does. It needs the Rust toolchain that the root `rust-toolchain.toml` pins, which rustup installs on first use.

## Locally

1. From the repository root, run `pnpm run bootstrap` once. It copies `apps/zumi-api/.env.example` to `apps/zumi-api/.env`, which holds the development secret of the `zumi-api` client, the search keys and SearXNG URL, empty, and the `DATABASE_URL` the tests use. With them empty, `web_search` asks only the site APIs, which need no key.
2. Run `pnpm run infra:up`. It starts the collector, Postgres on `127.0.0.1:5433` (`POSTGRES_HOST_PORT`) and Keycloak on `http://localhost:8180`. Postgres creates the `zumi_api` schema the first time its volume is made. When `POSTGRES_HOST_PORT` differs, set `ZUMI_API_DATABASE__URL` and `DATABASE_URL` in `.env`.
3. Run `pnpm exec nx run zumi-api:migrate`. It runs `cargo run -p zumi-api migrate`, which creates the `zumi_api` schema when missing and applies the embedded migrations, keeping their versions in `zumi_api._sqlx_migrations`. `cargo run -p zumi-api migrate down` reverts every migration.
4. Start the harness on `http://127.0.0.1:8300` (`[harness] url`).
5. Run `pnpm exec nx run zumi-api:dev`. The server listens on `127.0.0.1:8500`. `GET /health` answers `{"status":"ok","version":...}`.

An existing dev Keycloak keeps the realm it imported first, so after a realm change every API request is 401 until the change is applied or the `keycloak` schema is recreated. See "Changing the realm" in [`infra/keycloak/README.md`](../../../../infra/keycloak/README.md).

To try it without the app, get a `zumi-app` token the way `infra/keycloak/verify.py` signs in, then:

```bash
curl -H "Authorization: Bearer $TOKEN" 'http://127.0.0.1:8500/api/zumi/threads?kind=general'
```

```bash
curl -H "Authorization: Bearer $TOKEN" -H 'Accept: application/json, text/event-stream' \
  -H 'Idempotency-Key: call-1' -H 'Content-Type: application/json' http://127.0.0.1:8500/api/mcp \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"web_search","arguments":{"query":"analytical engine"}}}'
```

## In Docker Compose

`docker-compose.yaml` runs the service under the `apps` profile, and the root `docker-compose.yaml` includes it. It points `ZUMI_API_DATABASE__URL` at `postgres:5432` with the root `POSTGRES_*` variables, reaches Keycloak at `keycloak:8080` (`ZUMI_API_AUTH__URL`) while the issuer stays `http://localhost:8180/realms/zumi` (`[auth] public_url`), takes the client secret from the root `KEYCLOAK_API_CLIENT_SECRET` and sends traces to `otel-collector:4318` when tracing is on. It listens on `127.0.0.1:8500` (`API_HOST_PORT`). The image is built with cargo-chef and runs on distroless `cc` as `nonroot`, like the channel service's. Build it with `pnpm exec nx run zumi-api:build`. Both Rust Dockerfiles copy every workspace member, since Cargo won't load the workspace without them.

The one-shot `zumi-api-migrate` service runs the same image with `migrate` once Postgres is healthy, and `zumi-api` starts only after it exits successfully and Keycloak is healthy.

It adds `zumi-api` to `[hub] allowed_hosts`, so the harness can reach the hub at `http://zumi-api:8000/api/mcp`. Wherever it is deployed, `[hub] allowed_hosts` must include the host name in the harness's `[mcp_hub] url`. The hub answers any other host with 403, and the harness then runs its agents without hub tools, only logging a warning. The search keys come from `apps/zumi-api/.env`.

The service calls the harness at `API_HARNESS_URL`, `http://harness:8000` by default. This repository's compose project doesn't run the harness yet, so set `API_HARNESS_URL` in the root `.env`, such as `http://host.docker.internal:8300` for a harness started on the host.

## Migrations

To add a table, add the next numbered pair to `migrations/`, after `0001_create_tool_results.up.sql` and `0001_create_tool_results.down.sql`. Name tables without a schema: the connection's `search_path` picks it. `sqlx::migrate!` embeds the files in the binary, and `build.rs` rebuilds it when they change.

The `Migrations` GitHub workflow applies the migrations to a fresh Postgres, reverts them and applies them again.

## Checks

From the root, `pnpm exec nx run-many -t lint format:check test -p zumi-api` runs:

- `lint`: `cargo clippy -p zumi-api --all-targets -- -D warnings`, with the workspace's `clippy::pedantic` lints.
- `format:check`: `cargo fmt --check`. `format` runs `cargo fmt`.
- `test`: `cargo test -p zumi-api`.

Tests need no Keycloak, harness or search provider. `tests/service/fakes.rs` serves a fake realm, which signs app tokens with the RSA key in `crates/keycloak-auth/tests/fixtures` and answers exchanges with a token for the requested audience, a fake harness that keeps threads per user and records each request and its token, and fake search providers that answer each provider's real request paths with its real answer shape, fail with any status a test scripts or never answer, and record what they were asked. The schema and hub tests need Postgres: `#[sqlx::test]` reads `DATABASE_URL` from the environment or `.env` and creates a database per test.

```bash
DATABASE_URL=postgresql://zumi:zumi@127.0.0.1:5433/zumi cargo test -p zumi-api
```
