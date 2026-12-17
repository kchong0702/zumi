# Running the Zumi API

The Zumi API needs Keycloak to sign users in and to check, exchange and issue tokens, the Zumi harness to read chat history, and Postgres for its migrations, the `auth` module's tables and the MCP hub's `tool_results`. Read [the architecture overview](../architecture/overview.md) for what it does. It needs the Rust toolchain that the root `rust-toolchain.toml` pins, which rustup installs on first use.

## Locally

1. From the repository root, run `pnpm run bootstrap` once. It copies `apps/zumi-api/.env.example` to `apps/zumi-api/.env`, which holds the development secrets of the `zumi-api` and `zumi-app` clients, a development `ZUMI_API_SIGN_IN__TOKEN_KEY` for the offline tokens, the Exa, Tavily and Brave keys and the SearXNG URL, empty, and the `DATABASE_URL` the tests use. An `.env` copied before the sign-in change lacks `ZUMI_API_SIGN_IN__CLIENT_SECRET` and `ZUMI_API_SIGN_IN__TOKEN_KEY`; copy them from `.env.example`. An `.env` copied before each search provider got its own table has `ZUMI_API_SEARCH__EXA_API_KEY`, `ZUMI_API_SEARCH__BRAVE_API_KEY` and `ZUMI_API_SEARCH__SEARXNG_URL`, which the config refuses as unknown; rename them to `ZUMI_API_SEARCH__EXA__API_KEY`, `ZUMI_API_SEARCH__BRAVE__API_KEY` and `ZUMI_API_SEARCH__SEARXNG__URL`. Anywhere but a laptop, set a real key: `openssl rand -base64 32`. With them empty, `web_search` asks only the site APIs, which need no key.
2. Run `pnpm run infra:up`. It starts the collector, Postgres on `127.0.0.1:5433` (`POSTGRES_HOST_PORT`) and Keycloak on `http://localhost:8180`. Postgres creates the `zumi_api` schema the first time its volume is made. When `POSTGRES_HOST_PORT` differs, set `ZUMI_API_DATABASE__URL` and `DATABASE_URL` in `.env`.
3. Run `pnpm exec nx run zumi-api:migrate`. It runs `cargo run -p zumi-api migrate`, which creates the `zumi_api` schema when missing and applies the embedded migrations, keeping their versions in `zumi_api._sqlx_migrations`. `cargo run -p zumi-api migrate down` reverts every migration.
4. Start the harness on `http://127.0.0.1:8300` (`[harness] url`).
5. Run `pnpm exec nx run zumi-api:dev`. The server listens on `127.0.0.1:8500`. `GET /health` answers `{"status":"ok","version":...}`.

### Reranker

Search results are reranked only while `[search.rerank] url` is set (see [reranking](../architecture/overview.md#reranking)). To rerank with Novita's hosted `bge-reranker-v2-m3`, set these in `apps/zumi-api/.env`:

```bash
ZUMI_API_SEARCH__RERANK__URL=https://api.novita.ai/v3/openai
ZUMI_API_SEARCH__RERANK__API=cohere
ZUMI_API_SEARCH__RERANK__MODEL=baai/bge-reranker-v2-m3
ZUMI_API_SEARCH__RERANK__API_KEY=...
```

To rerank locally instead, start the reranker from the repository root, then set `ZUMI_API_SEARCH__RERANK__URL=http://localhost:8787` (`RERANKER_HOST_PORT`) in `apps/zumi-api/.env`:

```bash
docker compose --profile rerank up -d reranker
```

It runs Hugging Face's text-embeddings-inference with `BAAI/bge-reranker-v2-m3`, which it downloads once, about 2.3 GB, into the `reranker-data` volume. The image defaults to the Apple Silicon CPU one, `cpu-arm64-1.10`; on an x86_64 machine set `RERANKER_IMAGE=ghcr.io/huggingface/text-embeddings-inference:cpu-1.10` in the root `.env`. Loading the model takes more than the 3.5 GiB a Docker Desktop VM of 8 GiB had free beside other containers, and the kernel kills it; give Docker more memory or stop other containers first. It restarts at most three times when killed. `GET http://localhost:8787/health` answers 200 once it is ready. Without it, each search logs that the reranker failed and keeps the provider's order.

An existing dev Keycloak keeps the realm it imported first, so after a realm change every API request is 401 until the realm is imported again. From the repository root, stop Keycloak, drop and recreate its `keycloak` schema, then start and verify it. This deletes the local realm's users and offline tokens, so sign in again afterwards. See "Changing the realm" in [`infra/keycloak/README.md`](../../../../infra/keycloak/README.md).

```bash
docker compose stop keycloak
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "DROP SCHEMA keycloak CASCADE; CREATE SCHEMA keycloak;"'
pnpm exec nx run keycloak:up
pnpm exec nx run keycloak:verify
```

To try it without the app, run the browser half of sign-in the way `infra/keycloak/verify.py` does, with `scope=openid offline_access app search browse`, and send the code to the service. It answers a session token and an app token (`$TOKEN`):

```bash
curl -X POST -H 'Content-Type: application/json' http://127.0.0.1:8500/api/auth/session \
  -d '{"code":"'$CODE'","codeVerifier":"'$VERIFIER'","redirectUri":"http://127.0.0.1:53682/callback"}'
```

```bash
curl -H "Authorization: Bearer $TOKEN" 'http://127.0.0.1:8500/api/zumi/threads?kind=general'
```

The hub takes only run tokens. Record a run with a user token for `zumi-api`, such as `$TOKEN`, get a run token for that run and user (`$USER_ID`, the token's `sub`) as the harness (`$HARNESS_TOKEN`, a `zumi-harness` client-credentials token), then call the hub with it:

```bash
curl -X PUT -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  http://127.0.0.1:8500/api/runs/$RUN_ID -d '{"agent":"zumi"}'
curl -X POST -H "Authorization: Bearer $HARNESS_TOKEN" -H 'Content-Type: application/json' \
  http://127.0.0.1:8500/api/run-tokens -d '{"runId":"'$RUN_ID'","userId":"'$USER_ID'"}'
```

```bash
curl -H "Authorization: Bearer $RUN_TOKEN" -H "Run-Id: $RUN_ID" -H 'Accept: application/json, text/event-stream' \
  -H 'Idempotency-Key: call-1' -H 'Content-Type: application/json' http://127.0.0.1:8500/api/mcp \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"web_search","arguments":{"query":"analytical engine"}}}'
```

## In Docker Compose

`docker-compose.yaml` runs the service under the `apps` profile, and the root `docker-compose.yaml` includes it. It points `ZUMI_API_DATABASE__URL` at `postgres:5432` with the root `POSTGRES_*` variables, reaches Keycloak at `keycloak:8080` (`ZUMI_API_AUTH__URL`) while the issuer stays `http://localhost:8180/realms/zumi` (`[auth] public_url`), takes the `zumi-api` client secret from the root `KEYCLOAK_API_CLIENT_SECRET` and the `zumi-app` one from `KEYCLOAK_APP_CLIENT_SECRET`, and sends traces to `otel-collector:4318` when tracing is on. It listens on `127.0.0.1:8500` (`API_HOST_PORT`). The image is built with cargo-chef and runs on distroless `cc` as `nonroot`, like the channel service's. Build it with `pnpm exec nx run zumi-api:build`. Both Rust Dockerfiles copy every workspace member, since Cargo won't load the workspace without them.

The one-shot `zumi-api-migrate` service runs the same image with `migrate` once Postgres is healthy, and `zumi-api` starts only after it exits successfully and Keycloak is healthy.

It adds `zumi-api` to `[hub] allowed_hosts`, so the harness can reach the hub at `http://zumi-api:8000/api/mcp`. Wherever it is deployed, `[hub] allowed_hosts` must include the host name in the harness's `[mcp_hub] url`. The hub answers any other host with 403, and the harness then runs its agents without hub tools, only logging a warning. The search keys and `ZUMI_API_SIGN_IN__TOKEN_KEY` come from `apps/zumi-api/.env`. To rerank there, start the reranker and set `API_RERANK_URL=http://reranker:80`, its address inside Compose, in the root `.env`; the service takes it over the `ZUMI_API_SEARCH__RERANK__URL` in `apps/zumi-api/.env`, which is for a service started on the host.

The service calls the harness at `API_HARNESS_URL`, `http://harness:8000` by default. This repository's compose project doesn't run the harness yet, so set `API_HARNESS_URL` in the root `.env`, such as `http://host.docker.internal:8300` for a harness started on the host.

## Migrations

To add a table, add the next numbered pair to `migrations/`, after `0002_create_auth.up.sql` and `0002_create_auth.down.sql`. Name tables without a schema: the connection's `search_path` picks it. `sqlx::migrate!` embeds the files in the binary, and `build.rs` rebuilds it when they change.

The `Migrations` GitHub workflow applies the migrations to a fresh Postgres, reverts them and applies them again.

## Checks

From the root, `pnpm exec nx run-many -t lint format:check test -p zumi-api` runs:

- `lint`: `cargo clippy -p zumi-api --all-targets -- -D warnings`, with the workspace's `clippy::pedantic` lints.
- `format:check`: `cargo fmt --check`. `format` runs `cargo fmt`.
- `test`: `cargo test -p zumi-api`.

Tests need no Keycloak, harness or search provider. `tests/service/fakes.rs` serves a fake realm, which signs app, run and service-account tokens with the RSA key in `crates/keycloak-auth/tests/fixtures`, answers exchanges with a token for the requested audience, redeems the codes a test hands out, refreshes offline tokens narrowed to the asked scope, refuses a disabled user's with `invalid_grant` and records revocations, a fake harness that keeps threads per user and records each request and its token, and fake search providers, Tavily and a TEI reranker among them, that answer each one's real request paths with its real answer shape, fail with any status a test scripts or never answer, and record what they were asked. The fake reranker scores each text by its position, so the last scores highest and a reranked list comes back reversed. The schema, auth and hub tests need Postgres: `#[sqlx::test]` reads `DATABASE_URL` from the environment or `.env` and creates a database per test.

```bash
DATABASE_URL=postgresql://zumi:zumi@127.0.0.1:5433/zumi cargo test -p zumi-api
```
