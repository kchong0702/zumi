# Running the harness

## Locally

1. From the repository root, run `pnpm run bootstrap` once. It syncs the uv workspace, which holds the harness, and copies `apps/harness/.env.example` to `apps/harness/.env`.
2. Run `pnpm exec nx run harness:dev`. The server listens on `127.0.0.1:8300`. `GET /health` reports that it is up.

## Several processes

Run as many harness processes as you like on one Postgres, such as `[app] workers` above 1 or several replicas. Each one starts its own agent runtime, and its workers lease runs from the queue all processes share. A worker renews its lease every `leases.heartbeat` (10s), and the runtime gives the runs of a process that stopped renewing for `leases.dead_after` (30s) to another process, looking for them every `leases.sweep_interval` (15s); set these in `[agent_runtime] overrides` (see [runs and recovery](../architecture/overview.md#runs-and-recovery)). A process that shuts down waits up to 25 seconds for its runs, and a run still going resumes on another process. The outbox's messages, wakes included, are held the same way with `[runs] heartbeat_s` and `[runs] dead_after_s`. Processes reach each other through Postgres, so they need no other network between them.

Each process works on at most `[runs] max_workers` runs at once. A run that finds every process full waits as `pending` until a worker frees up. A process holds up to 31 Postgres connections with the default settings, 21 of the harness's own and 10 of its agent runtime's, so size `max_connections` for that many per process (see [connections and limits](../architecture/overview.md#connections-and-limits)).

While clients are reading a run, uvicorn waits for their connections before it shuts the app down, so a process with readers hands its runs over only once they leave or uvicorn stops waiting.

## In Docker Compose

`docker-compose.yaml` runs the harness under the `apps` profile, and the root `docker-compose.yaml` includes it. Build the image with `pnpm exec nx run harness:build`.

The one-shot `agent-runtime-migrate` service runs `agent-runtime migrate` and the one-shot `harness-migrate` service runs `alembic upgrade head`, both in the same image, once Postgres is healthy. `harness` starts only after both exit successfully, so `docker compose --profile apps up` applies new migrations before every start.

The image's first stage builds the agent runtime's wheel from `lib/agent-runtime` with Rust and `SQLX_OFFLINE=true`, so it checks the runtime's queries against the checked-in `.sqlx/` and needs no database. The Cargo workspace's other members are copied in only so that Cargo can read the workspace.

## Migrations

To change a table, edit its model in `src/features/<feature>/models.py`, then run `uv run alembic revision --autogenerate -m "<what changed>"` in `apps/harness` and check the new file in `migrations/versions/`. `uv run alembic check` says whether the models and the migrations still match. Alembic manages only the tables of the models `src/db/models.py` imports; LangGraph creates its own.

The `Migrations` GitHub workflow runs `alembic upgrade head`, `alembic check`, `alembic downgrade base` and `alembic upgrade head` against a fresh Postgres, then the `postgres` tests. To do the same locally without touching the `harness` schema, point `ZUMI_HARNESS_DATABASE__SCHEMA_NAME` at a scratch schema and drop it afterwards.

## Checks

From `apps/harness`: `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright` and `uv run pytest`, or `pnpm exec nx run-many -t lint format:check typecheck test` from the root.
