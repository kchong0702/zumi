# Getting started

The Zumi API needs Keycloak to sign users in and to check, exchange and issue tokens, the Zumi harness to open threads and read chat history, topic levels and notes' sources, and Postgres for its migrations, the `auth` module's tables, the MCP server's `tool_idempotency_keys`, the scheduled jobs and the users' preferences. It reaches users' long-term memory on Hindsight, and starts without it: until Hindsight answers, runs get no memory tools. It needs Gitea for users' wikis and an S3 bucket for source files, and starts without either. NATS JetStream, which tells it that a source a user cites changed, is optional too: without `ZUMI_API_NATS__URL` no refresh run starts. Read [the architecture overview](../architecture/overview.md) for what it does. It needs the Rust toolchain that the root `rust-toolchain.toml` pins, which rustup installs on first use.

## Locally

1. From the repository root, run `pnpm run bootstrap` once. It copies `apps/zumi-api/.env.example` to `apps/zumi-api/.env`, which holds the development secrets of the `zumi-api` and `zumi-app` clients, a development `ZUMI_API_SIGN_IN__OFFLINE_TOKEN_ENCRYPTION_KEY` for the offline tokens, the Exa, Tavily and Brave keys and the SearXNG URL, empty, the local Gitea admin's password, the source bucket's address and empty keys, the Google client's id and secret, empty, the development Hindsight key, `ZUMI_API_HINDSIGHT__API_KEY`, which is Docker Compose's default `HINDSIGHT_API_KEY`, the database URL, `ZUMI_API_DATABASE__URL`, and the NATS URL, `ZUMI_API_NATS__URL`. Set `ZUMI_API_NATS__CREDENTIALS` to the path of a `.creds` file for a server that asks for one, such as Synadia Cloud. An `.env` copied before the NATS URL or the Hindsight key was added needs that line from `.env.example`. An `.env` copied before the sign-in change lacks `ZUMI_API_SIGN_IN__CLIENT_SECRET` and `ZUMI_API_SIGN_IN__OFFLINE_TOKEN_ENCRYPTION_KEY`; copy them from `.env.example`. An `.env` copied before the search providers and the reranker got their own tables has names the config refuses as unknown: give each search provider's variable the prefix `ZUMI_API_SEARCH__PROVIDERS__`, as in `.env.example`, and rename `ZUMI_API_SEARCH__RERANK__*` to `ZUMI_API_RERANK__*`. An older `.env` also has the encryption key as `ZUMI_API_SIGN_IN__TOKEN_KEY`; rename it to `ZUMI_API_SIGN_IN__OFFLINE_TOKEN_ENCRYPTION_KEY`. Anywhere but a laptop, set a real key: `openssl rand -base64 32`. With them empty, `web_search` asks only the public sites, which need no key.
2. Run `pnpm run infra:up`. It starts the collector, Postgres on `127.0.0.1:5433` (`POSTGRES_HOST_PORT`), NATS with JetStream on `127.0.0.1:4222` (`NATS_HOST_PORT`), Keycloak on `http://localhost:8180` and Hindsight on `http://localhost:8890` (`HINDSIGHT_HOST_PORT`, `[hindsight] url`). Postgres creates the `zumi_api` schema the first time its volume is made. When `POSTGRES_HOST_PORT` differs, set `ZUMI_API_DATABASE__URL` in `.env`.
3. Run `pnpm exec nx run zumi-api:migrate`. It runs `cargo run -p zumi-api migrate`, which creates the `zumi_api` schema when missing and applies the embedded migrations, keeping their versions in `zumi_api._sqlx_migrations`. To revert the newest migration, run `cargo sqlx migrate revert --database-url "$ZUMI_API_DATABASE__URL?options=-csearch_path%3Dzumi_api"`.
4. Start the harness on `http://127.0.0.1:8300` (`[harness] url`).
5. Run `pnpm exec nx run zumi-api:dev`. The server listens on `127.0.0.1:8500`. `GET /health` answers `{"status":"ok","version":...}`.

### Wiki

The service makes each user's wiki on the local Gitea, which `pnpm run infra:up` starts on `http://localhost:3300`, as the admin `zumi-admin`. Make that admin once, with the password in `ZUMI_API_GITEA__PASSWORD`:

```bash
docker compose exec -u git gitea gitea admin user create --admin --username zumi-admin \
  --email zumi-admin@zumi.invalid --password dev-zumi-gitea-password --must-change-password=false
```

Until then every `POST /api/wiki-tokens` and `GET /api/wiki/notes` answers 502 `wiki_unavailable` and runs go on without the wiki. Use a password of its own anywhere but a laptop: the account can read every user's wiki. A Gitea started before the service made wikis lacks the two settings that keep users' accounts from making repos; `docker compose up -d gitea` starts it again with them.

### Jobs

Gitea's tokens don't expire, so one command deletes the wiki tokens older than `[gitea] token_ttl` and exits, with 1 when some of it failed. Nothing in the server starts it. Run it from `apps/zumi-api`:

```bash
cargo run -p zumi-api delete-old-wiki-tokens
```

| Command                  | Schedule    | What it does                                            |
| ------------------------ | ----------- | ------------------------------------------------------- |
| `delete-old-wiki-tokens` | `0 3 * * *` | Deletes the wiki tokens on Gitea older than `token_ttl` |

On Kubernetes, give it a `CronJob` with that `schedule`, the service's image and environment and `args: ["delete-old-wiki-tokens"]`. Until then, any cron on the host does, such as this crontab for Docker Compose. Without it, tokens pile up on Gitea and never stop working:

```text
0 3 * * * cd /path/to/zumi && docker compose --profile apps exec -T zumi-api /app/zumi-api delete-old-wiki-tokens
```

Two that run at once are safe: a token that is already gone counts as deleted.

### Source files

The raw files of sources go to a private S3 bucket. This repository's compose project runs none, so until you set one every `PUT /api/sources/{sha256}` answers 502 `sources_unavailable`; runs log it and go on. Files attached in the chat go to the same bucket, so every `POST /api/uploads` answers 502 `uploads_unavailable` too. To use Cloudflare R2, make a private bucket and an API token that reads and writes only it, then set these in `apps/zumi-api/.env`:

```bash
ZUMI_API_SOURCES__URL=https://<account id>.r2.cloudflarestorage.com
ZUMI_API_SOURCES__BUCKET=zumi-sources
ZUMI_API_SOURCES__ACCESS_KEY_ID=...
ZUMI_API_SOURCES__SECRET_ACCESS_KEY=...
```

Any S3-compatible server works the same way, with its own `ZUMI_API_SOURCES__REGION`.

### Google accounts

Gmail, Google Calendar and Google Drive on the Skills & MCP page need an OAuth client of your own at Google. Until you set one, they show as not set up and everything else works. Google's [Personal mode](https://developers.google.com/workspace/guides/configure-mcp-servers) makes one for a single Google account, for your own use:

1. Open Google's guide, go to its section on creating the OAuth client, and open the Personal mode link for a **Desktop app**. If the page opens with another **Application type**, change it to **Desktop app**. Zumi's app receives Google's answer on a port of your own computer, so a **Web application** client doesn't work.
2. Under **Select Project**, choose a project or create a new one, and give the client a name, such as Zumi.
3. Check that **Use this client for an AI-powered agent** is selected. Without it, Google refuses every tool call with `invalid token`.
4. Accept the policy and select **Continue**. Google turns on the Gmail, Calendar and Drive APIs and their MCP services, and makes the client.
5. Copy the client's id and secret into `apps/zumi-api/.env`, and restart the service:

```bash
ZUMI_API_CONNECTIONS__GOOGLE__CLIENT_ID=...
ZUMI_API_CONNECTIONS__GOOGLE__CLIENT_SECRET=...
```

To let other Google accounts connect, make the client by hand as the same guide describes: turn on `gmail.googleapis.com`, `calendar-json.googleapis.com`, `drive.googleapis.com`, `gmailmcp.googleapis.com`, `calendarmcp.googleapis.com` and `drivemcp.googleapis.com`, set up the consent screen with those accounts as test users, add the scopes that `catalog.yaml` lists, and create a **Desktop app** client with the AI-powered agent setting on.

An account connected before Gmail or Calendar needed more access shows **Update** on the page, then **Reconnect**, where Google asks for the new access.

The `connections` and `tasks` scopes are new in the realm. Import the realm again (below), or no sign-in is accepted. Migration `create_connected_accounts` ends every app session, because an offline token from before the scope gets no run token, so the app asks each user to sign in once.

A dev database that already ran `create_wiki_tokens`, `create_connected_calls` or an earlier version of `create_schedules` or `create_connected_accounts` refuses to migrate, because the files changed. Drop the `zumi_api` schema with `DROP SCHEMA zumi_api CASCADE`, then migrate again. This empties the service's tables.

### Reranker

Search results are reranked only while `[rerank] url` is set (see [reranking](../architecture/overview.md#reranking)). To rerank with Novita's hosted `bge-reranker-v2-m3`, set these in `apps/zumi-api/.env`:

```bash
ZUMI_API_RERANK__URL=https://api.novita.ai/v3/openai
ZUMI_API_RERANK__API=cohere
ZUMI_API_RERANK__MODEL=baai/bge-reranker-v2-m3
ZUMI_API_RERANK__API_KEY=...
```

To rerank locally instead, start the reranker from the repository root, then set `ZUMI_API_RERANK__URL=http://localhost:8787` (`RERANKER_HOST_PORT`) in `apps/zumi-api/.env`:

```bash
docker compose --profile rerank up -d reranker
```

It runs Hugging Face's text-embeddings-inference with `BAAI/bge-reranker-v2-m3`, which it downloads once, about 2.3 GB, into the `reranker-data` volume. The image defaults to the Apple Silicon CPU one, `cpu-arm64-1.10`; on an x86_64 machine set `RERANKER_IMAGE=ghcr.io/huggingface/text-embeddings-inference:cpu-1.10` in the root `.env`. Loading the model takes more than the 3.5 GiB a Docker Desktop VM of 8 GiB had free beside other containers, and the kernel kills it; give Docker more memory or stop other containers first. It restarts at most three times when killed. `GET http://localhost:8787/health` answers 200 once it is ready. Without it, each search logs that the reranker failed and keeps the provider's order.

An existing dev Keycloak keeps the realm it imported first, so after a realm change every API request is 401 until the realm is imported again. From the repository root, stop Keycloak, drop and recreate its `keycloak` schema, then start it. This deletes the local realm's users and offline tokens, so sign in again afterwards. See [Changing the realm](../../../../README.md#changing-the-realm).

```bash
docker compose stop keycloak
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "DROP SCHEMA keycloak CASCADE; CREATE SCHEMA keycloak;"'
docker compose up -d --wait keycloak
```

To try it without the app, sign in to `zumi-app` in a browser with PKCE and `scope=openid offline_access app search browse schedule connections tasks`, and send the code to the service. It answers a session token and an app token (`$TOKEN`):

```bash
curl -X POST -H 'Content-Type: application/json' http://127.0.0.1:8500/api/auth/session \
  -d '{"code":"'$CODE'","codeVerifier":"'$VERIFIER'","redirectUri":"http://127.0.0.1:53682/callback"}'
```

```bash
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  http://127.0.0.1:8500/api/threads -d '{"kind":"general"}'
curl -H "Authorization: Bearer $TOKEN" 'http://127.0.0.1:8500/api/threads?kind=general'
curl -X PUT -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  http://127.0.0.1:8500/api/preferences -d '{"followUp":"steer","capabilitiesOff":["google-calendar"],"runLimit":0.5,"dailyLimit":3}'
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8500/api/wiki/notes
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8500/api/wiki/notes/k8s/pods.md
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8500/api/topics
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8500/api/usage
```

The MCP server takes only run tokens. Record a run with a user token for `zumi-api`, such as `$TOKEN`, get a run token for that run and user (`$USER_ID`, the token's `sub`) as the harness (`$HARNESS_TOKEN`, a `zumi-harness` client-credentials token), then call the MCP server with it:

```bash
curl -X PUT -H "Authorization: Bearer $TOKEN" \
  http://127.0.0.1:8500/api/runs/$RUN_ID
curl -X POST -H "Authorization: Bearer $HARNESS_TOKEN" -H 'Content-Type: application/json' \
  http://127.0.0.1:8500/api/run-tokens -d '{"runId":"'$RUN_ID'","userId":"'$USER_ID'"}'
```

```bash
curl -H "Authorization: Bearer $RUN_TOKEN" -H "Run-Id: $RUN_ID" -H 'Accept: application/json, text/event-stream' \
  -H 'Idempotency-Key: call-1' -H 'Content-Type: application/json' http://127.0.0.1:8500/api/mcp \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"web_search","arguments":{"query":"analytical engine"}}}'
```

## In Docker Compose

`docker-compose.yaml` runs the service under the `apps` profile, and the root `docker-compose.yaml` includes it. It points `ZUMI_API_DATABASE__URL` at `postgres:5432` with the root `POSTGRES_*` variables, reaches Keycloak at `keycloak:8080` (`ZUMI_API_AUTH__URL`) while the issuer stays `http://localhost:8180/realms/zumi` (`[auth] public_url`), takes the `zumi-api` and `zumi-app` client secrets from `apps/zumi-api/.env`, which must match the root `KEYCLOAK_API_CLIENT_SECRET` and `KEYCLOAK_APP_CLIENT_SECRET`, reads NATS at `nats:4222` (`ZUMI_API_NATS__URL`), and sends traces to `otel-collector:4318` (`OTLP_ENDPOINT`) when tracing is on. It listens on `127.0.0.1:8500` (`API_HOST_PORT`). The image is built with cargo-chef and runs on distroless `cc` as `nonroot`, like the channel service's. Build it with `pnpm exec nx run zumi-api:build`. Both Rust Dockerfiles copy every workspace member, since Cargo won't load the workspace without them.

The one-shot `zumi-api-migrate` service runs the same image with `migrate` once Postgres is healthy, and `zumi-api` starts only after it exits successfully and Keycloak is healthy.

It reaches Hindsight at `http://hindsight:8888` (`ZUMI_API_HINDSIGHT__URL`) with `HINDSIGHT_API_KEY` from the root `.env`, which Hindsight checks too, and `dev-hindsight-api-key` when it is unset. Set a key of your own anywhere but a laptop: it reaches every user's memory. A Hindsight started before it required the key answers without one; `docker compose up -d hindsight` starts it again with the key and its tool list.

It reaches Gitea at `http://gitea:3000`, the address it also gives the harness for each wiki, so a harness started on the host can't use the wiki of a service started in Compose. The Gitea password and the source bucket come from `apps/zumi-api/.env`.

It adds `zumi-api` to `[mcp] allowed_hosts`, so the harness can reach the MCP server at `http://zumi-api:8000/api/mcp`. Wherever it is deployed, `[mcp] allowed_hosts` must include the host name in the harness's `[mcp] url`. The MCP server answers any other host with 403, and the harness then runs without MCP tools, only logging a warning. The search keys and `ZUMI_API_SIGN_IN__OFFLINE_TOKEN_ENCRYPTION_KEY` come from `apps/zumi-api/.env`. To rerank there, start the reranker and set `API_RERANK_URL=http://reranker:80`, its address inside Compose, in the root `.env`; the service takes it over the `ZUMI_API_RERANK__URL` in `apps/zumi-api/.env`, which is for a service started on the host.

The service calls the harness at `API_HARNESS_URL`, `http://harness:8000` by default. This repository's compose project doesn't run the harness yet, so set `API_HARNESS_URL` in the root `.env`, such as `http://host.docker.internal:8300` for a harness started on the host.

## Migrations

To add a table, install the CLI once with `cargo install sqlx-cli --version 0.9.1 --locked --no-default-features --features rustls,postgres`, then run `cargo sqlx migrate add <name>` in `apps/zumi-api`, and write the SQL in the two files it creates. Name tables without a schema: the connection's `search_path` picks it. `sqlx::migrate!` embeds the files in the binary, and `build.rs` rebuilds it when they change.

The compiler checks every query against the answers saved in `.sqlx/`, so a build needs no database. After you change a query or a table, run `pnpm exec nx run zumi-api:prepare` and commit `.sqlx/`. It migrates your development database, then asks it about each query.

The `Migrations` GitHub workflow applies the migrations to a fresh Postgres, reverts them, applies them again and checks that `.sqlx/` matches the queries.

## Checks

From the root, `pnpm exec nx run-many -t lint format:check test -p zumi-api` runs:

- `lint`: `cargo clippy -p zumi-api --all-targets -- -D warnings`, with the workspace's `clippy::pedantic` lints.
- `format:check`: `cargo fmt --check`. `format` runs `cargo fmt`.
- `test`: `cargo test -p zumi-api`, on the database in `ZUMI_API_DATABASE__URL` unless `DATABASE_URL` names another, and the NATS server in `ZUMI_API_NATS__URL` unless `NATS_URL` does.

Tests need no Keycloak, harness, Gitea, S3 bucket or search provider. `tests/integration/common.rs` serves a fake realm, which signs app, run and service-account tokens with the RSA key in `lib/keycloak-auth/tests/fixtures`, answers exchanges with a token for the requested audience, redeems the codes a test hands out, refreshes offline tokens narrowed to the asked scope, refuses a disabled user's with `invalid_grant` and records revocations, a fake harness that keeps threads per user and records each request and its token, and fake search providers, Tavily and a TEI reranker among them, that answer each one's real request paths with its real answer shape, fail with any status a test scripts or never answer, and record what they were asked. The fake reranker scores each text by its position, so the last scores highest and a reranked list comes back reversed. `tests/integration/common/gitea.rs` is a Gitea that takes only the admin and keeps repos, accounts, who reaches what, tokens and files, and `tests/integration/common/bucket.rs` a bucket that takes only signed requests. The marketplace and connections tests write their own catalogs. `tests/integration/common/accounts.rs` is Google's token and revocation endpoints, a second provider's adapter and MCP servers over HTTP that take only live access tokens, and Hindsight's MCP server per bank and its bank endpoint, which take only the test key. The `citations.refresh` tests need a NATS server with JetStream, which `NATS_URL` names; each makes a stream of its own there and deletes it. The schema, auth, MCP, wiki, sources, uploads, schedules, refreshes, marketplace and connections tests, and those that send quiz answers or run an experiment, which read the user's daily limit, need Postgres: `#[sqlx::test]` reads `DATABASE_URL` from the environment and creates a database per test.

```bash
DATABASE_URL=postgresql://zumi:zumi@127.0.0.1:5433/zumi NATS_URL=nats://127.0.0.1:4222 cargo test -p zumi-api
```
