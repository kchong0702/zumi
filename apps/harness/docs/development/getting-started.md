# Running the harness

## Locally

1. From the repository root, run `pnpm run bootstrap` once. It syncs the uv workspace, which holds the harness, and copies `apps/harness/.env.example` to `apps/harness/.env`.
2. Run `pnpm exec nx run harness:dev`. The server listens on `127.0.0.1:8300`. `GET /health` reports that it is up.

## In Docker Compose

`docker-compose.yaml` runs the harness under the `apps` profile, and the root `docker-compose.yaml` includes it. Build the image with `pnpm exec nx run harness:build`.

The one-shot `harness-migrate` service runs `alembic upgrade head` in the same image once Postgres is healthy. `harness` starts only after it exits successfully, so `docker compose --profile apps up` applies new migrations before every start.

## Migrations

To change a table, edit its model in `src/features/<feature>/models.py`, then run `uv run alembic revision --autogenerate -m "<what changed>"` in `apps/harness` and check the new file in `migrations/versions/`. `uv run alembic check` says whether the models and the migrations still match. Alembic manages only the tables of the models `src/db/models.py` imports; LangGraph creates its own.

The `Migrations` GitHub workflow runs `alembic upgrade head`, `alembic check`, `alembic downgrade base` and `alembic upgrade head` against a fresh Postgres, then the `postgres` tests. To do the same locally without touching the `harness` schema, point `ZUMI_HARNESS_DATABASE__SCHEMA_NAME` at a scratch schema and drop it afterwards.

## Checks

From `apps/harness`: `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright` and `uv run pytest`, or `pnpm exec nx run-many -t lint format:check typecheck test` from the root.
