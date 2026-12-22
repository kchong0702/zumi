# Running the harness

## Locally

1. From the repository root, run `pnpm run bootstrap` once. It syncs the uv workspace, which holds the harness, and copies `apps/harness/.env.example` to `apps/harness/.env`.
2. Run `pnpm exec nx run harness:dev`. The server listens on `127.0.0.1:8300`. `GET /health` reports that it is up.

## Sandboxes

Runs execute code, and browse with `[browser] transport = "e2b"`, in E2B sandboxes (see [sandboxes](../architecture/overview.md#sandboxes)). Development and production both use hosted E2B for now:

1. Put the E2B team's key in `.env` as `E2B_API_KEY`.
2. Run `pnpm exec nx run harness:sandbox-templates` once, and again after changing `src/clients/sandbox_templates.py`, or `lakefile.toml` or `lean-toolchain` in `src/clients/lean_project/`. `Axioms.lean` there needs no rebuild, since the harness hands it to the Lean sandbox with each proof. It builds the `zumi-code`, `zumi-browser`, `zumi-extract`, `zumi-draw`, `zumi-visuals` and `zumi-lean` templates on E2B. `zumi-extract` downloads Docling's models from Hugging Face while it builds, so a build that hits Hugging Face's rate limit (429) fails; build it again later. `zumi-lean` downloads Lean and about 7 GB of Mathlib's build cache, so it takes several minutes. Sothoth checks Lean proofs only when `E2B_API_KEY` is set.
3. Sandboxes have no internet unless `[sandbox] internet = true`, and then they reach only public addresses (see [internet](../architecture/overview.md#internet)).

A self-hosted E2B (e2b-dev/runtime) needs no code change: set `[sandbox] domain` to its domain and build the templates there.

The tests run sandboxes against a stand-in for E2B. `tests/clients/test_sandbox_e2b.py` starts real ones, and runs only when `E2B_API_KEY` is set; its browser test needs the `zumi-browser` template built first, and its Lean test the `zumi-lean` one. Its internet test checks that a sandbox with the internet reaches a public site but no private address.

`tests/agents/sothoth/tools/test_lean.py` checks real Lean proofs in a local container in place of the Lean sandbox. Those tests run only when `ZUMI_HARNESS_TEST_LEAN_IMAGE` names a Docker tag: it builds the Dockerfile E2B's SDK writes for the `zumi-lean` template under that tag, which downloads Mathlib the first time, and starts a container from it for each sandbox, named after the tag with a number added. Each proof loads Mathlib three times, so give Docker at least 4 GB of free memory, or each takes minutes:

```bash
ZUMI_HARNESS_TEST_LEAN_IMAGE=zumi-lean uv run pytest tests/agents/sothoth/tools/test_lean.py
```

### Sources

The research agent reads sources with `fetch_source` (see [sources](../architecture/overview.md#sources)). Web pages, GitHub files, arXiv's HTML and YouTube captions are read in the harness's process and need nothing else. PDFs, and pages that show no text until JavaScript runs, are read in the `zumi-extract` sandbox, so they need `E2B_API_KEY` and that template; rendering a page also needs `[sandbox] internet = true`. `[sources]` in `config.toml` sets the download timeout and size limit, which also bounds what the sandbox gives back, the User-Agent, how much of a source one answer shows, the longest piece of a paragraph pySBD splits at once, the sandbox's time limits, how long Chromium lets a page's scripts run, whether Docling reads formulas, the caption languages, and the most bytes and pages a file the user uploads may have (`upload_max_bytes` and `upload_max_pages`).

The ledger is the `research_sources`, `research_source_versions`, `research_snapshots` and `research_reads` tables, which `harness:migrate` creates. The raw files go to the Zumi API's `PUT /api/sources/<sha256>`, which is #60 and isn't built yet: until it is, reads have no `file_id`, and with the Zumi API running each read logs "the source's raw file was not kept".

A file the user uploads reaches the research agent as `asset:<sha256>` in their message, and `fetch_source` fetches it from the Zumi API's `GET /api/uploads/<sha256>` with the run's token (see [uploads](../architecture/overview.md#uploads)). Neither that endpoint nor the app's upload is built yet, so locally `fetch_source` answers that the file isn't one the user uploaded, or that the run can't reach the Zumi API.

The sources tests use a stand-in website, YouTube and sandbox. The visuals tests answer with YouTube's oEmbed, Wikimedia Commons' and Openverse's answers as recorded in `tests/infrastructure/sources/fixtures/`, so no test calls them. Two run the sandbox's own steps in Docker containers instead of E2B, when `ZUMI_HARNESS_TEST_DOCLING_CONTAINER` names a running container with Docling and `ZUMI_HARNESS_TEST_CHROMIUM_CONTAINER` one with `chromium-headless-shell`:

```bash
docker run -d --name docling -e DOCLING_ARTIFACTS_PATH=/opt/app-root/src/.cache/docling/models \
  -e HF_HUB_OFFLINE=1 --entrypoint sleep quay.io/docling-project/docling-serve-cpu:latest infinity
printf 'FROM debian:trixie-slim\nRUN apt-get update && apt-get install -y --no-install-recommends chromium-headless-shell ca-certificates\n' \
  | docker build -t chromium-headless-shell -
docker run -d --name chromium --entrypoint sleep chromium-headless-shell infinity
ZUMI_HARNESS_TEST_DATABASE_URL=<as above> ZUMI_HARNESS_TEST_DOCLING_CONTAINER=docling \
  ZUMI_HARNESS_TEST_CHROMIUM_CONTAINER=chromium uv run pytest tests/infrastructure/sources
```

The Docling Serve image has no formula model, so its test reads with `pdf_formulas = false`.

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
