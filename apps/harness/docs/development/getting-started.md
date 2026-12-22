# Running the harness

## Locally

1. From the repository root, run `pnpm run bootstrap` once. It syncs the uv workspace, which holds the harness, and copies `apps/harness/.env.example` to `apps/harness/.env`.
2. Run `pnpm exec nx run harness:dev`. The server listens on `127.0.0.1:8300`. `GET /health` reports that it is up.

## Several processes

Run as many harness processes as you like on one Postgres, such as `[app] workers` above 1 or several replicas. Each one works on the runs it starts, marks them alive every `[runs] heartbeat_s` seconds and takes over the runs of a process that stopped marking its runs alive for `[runs] dead_after_s` seconds, at most `[runs] sweep_s` seconds later (see [runs and recovery](../architecture/overview.md#runs-and-recovery)). A process that shuts down hands its runs over at once. Processes reach each other through Postgres `LISTEN/NOTIFY`, so they need no other network between them.

Each process works on at most `[runs] max_workers` runs at once. A run that finds every process full waits as `pending` until a worker frees up, or ends as a timeout after `[runs] pending_timeout_s`, and a sweep takes over no more runs than the process has free workers for. A process holds up to 21 Postgres connections with the default settings, so size `max_connections` for that many per process (see [connections and limits](../architecture/overview.md#connections-and-limits)).

While clients are reading a run, uvicorn waits for their connections before it shuts the app down, so a process with readers hands its runs over only once they leave or uvicorn stops waiting.

## In Docker Compose

`docker-compose.yaml` runs the harness under the `apps` profile, and the root `docker-compose.yaml` includes it. Build the image with `pnpm exec nx run harness:build`.

The one-shot `harness-migrate` service runs `alembic upgrade head` in the same image once Postgres is healthy. `harness` starts only after it exits successfully, so `docker compose --profile apps up` applies new migrations before every start.

## Migrations

To change a table, edit its model in `src/features/<feature>/models.py`, then run `uv run alembic revision --autogenerate -m "<what changed>"` in `apps/harness` and check the new file in `migrations/versions/`. `uv run alembic check` says whether the models and the migrations still match. Alembic manages only the tables of the models `src/db/models.py` imports; LangGraph creates its own.

The `Migrations` GitHub workflow runs `alembic upgrade head`, `alembic check`, `alembic downgrade base` and `alembic upgrade head` against a fresh Postgres, then the `postgres` tests. To do the same locally without touching the `harness` schema, point `ZUMI_HARNESS_DATABASE__SCHEMA_NAME` at a scratch schema and drop it afterwards.

## Checks

From `apps/harness`: `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright` and `uv run pytest`, or `pnpm exec nx run-many -t lint format:check typecheck test` from the root.
