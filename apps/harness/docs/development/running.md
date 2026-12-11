# Running the harness

The harness needs Postgres for its threads, runs, events, transcript, usage and LangGraph checkpoints, and Keycloak for the tokens every request carries. Hindsight, which keeps what users tell Zumi about themselves, is optional: without `ZUMI_HARNESS_MEMORY__URL` nothing is remembered. Read [the architecture overview](../architecture/overview.md#what-postgres-keeps) for what each table holds.

## Locally

1. From the repository root, run `pnpm run bootstrap` once. It syncs the uv workspace, which holds the harness, and copies `apps/harness/.env.example` to `apps/harness/.env`. Fill in the model keys you have. It sets `KEYCLOAK_HARNESS_CLIENT_SECRET` to the realm's development value, `ZUMI_HARNESS_MCP_HUB__URL` to the local Zumi API's MCP hub, which serves `web_search`, and `ZUMI_HARNESS_MCP_HUB__API_URL` to the Zumi API itself, which registers runs and issues their run tokens; without the Zumi API running, the agents run without the hub's tools. An `.env` made before the hub came keeps the unused `TAVILY_API_KEY` and `EXA_API_KEY`; add the variables to it to get search back. An `.env` made before run tokens came has the hub's URL without `ZUMI_HARNESS_MCP_HUB__API_URL`, which the settings refuse; add it.
2. Run `pnpm run infra:up`. It starts the collector, Postgres with pgvector on `127.0.0.1:5433` (`POSTGRES_HOST_PORT`), built the first time from `infra/postgres/Dockerfile`, Keycloak on `http://localhost:8180`, and Hindsight on `http://127.0.0.1:8890` (`HINDSIGHT_HOST_PORT`), which `ZUMI_HARNESS_MEMORY__URL` in `.env` points at. Postgres creates the `harness` and `hindsight` schemas the first time its volume is made, and `[database] url` in `config.toml` points at it. A volume made before Hindsight came has no `hindsight` schema; Hindsight's migrations create it and the pgvector extension when it starts. That volume was made by `postgres:17-alpine`, which the Dockerfile builds on, adding only pgvector, so its text indexes keep the collation they were built with and need no reindex. Don't run the volume on a Debian-based image such as `pgvector/pgvector:pg17`: glibc sorts text differently from Alpine's musl, so every text index, Keycloak's included, would silently return wrong rows until you `REINDEX DATABASE` each database. Hindsight's image is about 6 GB and the service uses about 1.5 GB of memory. Hindsight extracts what each retain keeps with the retain mission and `HINDSIGHT_LLM_MODEL` (`glm-5.3` by default) on the OpenAI-compatible gateway, at `AIGW_BASE_URL` with `AIGW_API_KEY`; set both in the root `.env` to the values in `apps/harness/.env`. Hindsight won't start with a model and no key, so unless both `AIGW_API_KEY` and `AIGW_BASE_URL` are set compose starts it with no model, because a key with no base URL would send the gateway key to api.openai.com (`HINDSIGHT_API_LLM_PROVIDER=none`): it keeps each user message as written, low-value ones included, makes no observations and recalls with its local embedding model. A gateway that is down when Hindsight starts only gets a warning in its log; extraction fails until the gateway is back. A root `.env` made before this has `HINDSIGHT_LLM_PROVIDER`, `HINDSIGHT_LLM_BASE_URL` and `HINDSIGHT_LLM_API_KEY`, which compose no longer reads; set `AIGW_BASE_URL` and `AIGW_API_KEY` instead.
3. Run `pnpm exec nx run harness:migrate`. It runs the harness's Alembic migrations (`uv run alembic upgrade head`), which create the `harness` schema when missing and the harness's tables, and keep their version in `harness.alembic_version`. Each run holds a Postgres advisory lock while it migrates, so two that start together migrate one after the other. Run it again after you pull a new migration.
4. Run `pnpm exec nx run harness:dev`. The server listens on `127.0.0.1:8300` and creates LangGraph's tables when it starts. `GET /health` reports that it is up.

Sothoth's browser needs Node 22 or newer for `npx`.

To call an agent, get a token for `zumi-harness` from the realm, the way the channel service will: sign in as `zumi-app` and exchange the token as `zumi-channel` for the `zumi-harness` audience, as `infra/keycloak/verify.py` does. Ask for your general thread, or a `subject` thread with `"subject"` or a new `deep_research` one, then run on it:

```bash
THREAD_ID=$(curl -s http://127.0.0.1:8300/sothoth/threads \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"kind": "general"}' | jq -r .id)
curl -N http://127.0.0.1:8300/sothoth \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"threadId": "'"$THREAD_ID"'", "runId": "'"$(uuidgen)"'", "messages": [{"id": "1", "role": "user", "content": "Hi"}]}'
curl http://127.0.0.1:8300/sothoth/threads/$THREAD_ID/messages \
  -H "Authorization: Bearer $TOKEN"
```

Zumi, at `/zumi`, takes the same body with `"forwardedProps": {"mode": "research"}`: `normal` (the default), `research` or `deep_research`. Only Zumi reads the mode. Zumi gets the hub's read tools but `web_search`, and Sothoth gets `web_search` once it reads `find-sources`, from the Zumi API at `ZUMI_HARNESS_MCP_HUB__URL`, with `KEYCLOAK_HARNESS_CLIENT_SECRET`, which is `dev-zumi-harness-secret` with the realm's local development values. The harness registers each run with the Zumi API at `ZUMI_HARNESS_MCP_HUB__API_URL` and calls the hub with the run's tokens, fetching a new one `[mcp_hub] renew_before_s` seconds (30 by default) before the last expires (see [run tokens](../architecture/overview.md#run-tokens)); the Zumi API refuses a run of a user it holds no offline token for, which it keeps once the user signs in through its `POST /api/auth/session`. Start the Zumi API as its own `docs/development/running.md` says.

`GET /sothoth/threads` lists your threads, newest first, a page at a time with `limit` (default 50, at most 100) and `offset`.

The harness runs only the last user message in `messages`. A body without one gets 422 and nothing is recorded.

The run goes on when `curl` stops. To pick it up again, send the same body with the id of the last event you got, or ask for its events:

```bash
curl -N http://127.0.0.1:8300/sothoth/runs/$RUN_ID/events \
  -H "Authorization: Bearer $TOKEN" \
  -H "Last-Event-ID: 41"
curl -X POST http://127.0.0.1:8300/sothoth/runs/$RUN_ID/cancel \
  -H "Authorization: Bearer $TOKEN"
```

## Several processes

Run as many harness processes as you like on one Postgres, such as `[app] workers` above 1 or several replicas. Each one works on the runs it starts, marks them alive every `[runs] heartbeat_s` seconds and takes over the runs of a process that stopped marking its runs alive for `[runs] dead_after_s` seconds, at most `[runs] sweep_s` seconds later (see [runs and recovery](../architecture/overview.md#runs-and-recovery)). A process that shuts down hands its runs over at once. Processes reach each other through Postgres `LISTEN/NOTIFY`, so they need no other network between them.

Each process works on at most `[runs] max_workers` runs at once. A run past that gets 503 with `Retry-After`, and a sweep takes over no more runs than the process has free workers for. A process holds up to 23 Postgres connections with the default settings, so size `max_connections` for that many per process (see [connections and limits](../architecture/overview.md#connections-and-limits)).

While clients are reading a run, uvicorn waits for their connections before it shuts the app down, so a process with readers hands its runs over only once they leave or uvicorn stops waiting.

## In Docker Compose

`docker-compose.yaml` runs the harness under the `apps` profile, and the root `docker-compose.yaml` includes it. It waits for Postgres and Keycloak, but not for Hindsight, which is optional: until Hindsight answers at `hindsight:8888`, each turn logs that recall and retain failed and goes on without memories. It points `ZUMI_HARNESS_DATABASE__URL` at `postgres:5432` with the root `POSTGRES_*` variables, fetches the realm's keys from `keycloak:8080`, calls the Zumi API and its hub at `zumi-api:8000` and sends traces to `otel-collector:4318` when tracing is on. Build the image with `pnpm exec nx run harness:build`, then apply its migrations with:

```bash
docker compose run --rm --no-deps harness alembic upgrade head
```

The image has no Node, so Sothoth can't start Playwright MCP inside it, and `[browser]` can't be switched to a running Playwright MCP server from the environment yet. Run the harness locally to use the browser.

## Migrations

To change a table, edit it in `src/infrastructure/persistence/tables.py`, then run `uv run alembic revision --autogenerate -m "<what changed>"` in `apps/harness` and check the new file in `migrations/versions/`. `uv run alembic check` says whether the tables and the migrations still match. Alembic manages only the tables in that module's `metadata`; LangGraph creates its own.

The `Migrations` GitHub workflow runs `alembic upgrade head`, `alembic check`, `alembic downgrade base` and `alembic upgrade head` against a fresh Postgres, then the `postgres` tests. To do the same locally without touching the `harness` schema, point `ZUMI_HARNESS_DATABASE__SCHEMA_NAME` at a scratch schema and drop it afterwards.

## Checks

From `apps/harness`: `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright` and `uv run pytest`, or `pnpm exec nx run-many -t lint format:check typecheck test` from the root.

Tests need no database or Keycloak. They make their own RSA key and serve its JWKS from a local HTTP server. Tests marked `postgres` run only when `ZUMI_HARNESS_TEST_DATABASE_URL` points at a Postgres, for example:

```bash
ZUMI_HARNESS_TEST_DATABASE_URL=postgresql+psycopg://zumi:zumi@127.0.0.1:5433/zumi uv run pytest -m postgres
```

Each of those tests works in a schema of its own and drops it. The recovery tests start two or three apps on that schema, one standing in for a replica that dies or shuts down mid-run, with a tool that waits until the test lets it answer. Readers in those tests look again only after 30 seconds, so a test that follows a run within its time limit passes only when `NOTIFY` works.

Tests that call a real Hindsight run only when `ZUMI_HARNESS_TEST_HINDSIGHT_URL` points at one, such as `http://127.0.0.1:8890`. Each works in a bank of its own and deletes it, but one uses the test user's fixed id, so don't point it at a Hindsight that holds that user's memories. pytest's header names the Hindsight and its retain extraction mode, read from a bank it makes and deletes, or says `unreachable` when Hindsight doesn't answer. The mode does not say whether a model was called. Against a Hindsight compose started with no model, the tests prove recall, isolation, edits, invalidation and poisoning, but not what a model extracts or skips.

## Memory eval

`evals/memory/` scores a memory store on our own scenarios and on LongMemEval. It is not part of `uv run pytest`'s default run; run it from `apps/harness` with:

```bash
uv run python -m evals.memory --store hindsight --url http://127.0.0.1:8890
```

See `evals/memory/README.md` for what it measures, the stores it can run and what it needs.
