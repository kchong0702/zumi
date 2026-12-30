# Running the harness

The harness needs Postgres for its threads, runs, events, transcript, usage and LangGraph checkpoints, and Keycloak for the tokens every request carries. Hindsight, which keeps what users tell Zumi about themselves, is optional: without `ZUMI_HARNESS_MEMORY__URL` nothing is remembered. NATS JetStream, which carries messages to other services, such as source refreshes to the Zumi API, is optional too: without `ZUMI_HARNESS_NATS__URL` they stay in the outbox. Read [the architecture overview](../architecture/overview.md#what-postgres-keeps) for what each table holds.

## Locally

1. From the repository root, run `pnpm run bootstrap` once. It syncs the uv workspace, which holds the harness and the agent runtime, builds the runtime's binary with the Rust toolchain the root `rust-toolchain.toml` pins, and copies `apps/harness/.env.example` to `apps/harness/.env` and `lib/agent-runtime/.env.example` to `lib/agent-runtime/.env`. Fill in the model keys you have. It sets `KEYCLOAK_HARNESS_CLIENT_SECRET` to the realm's development value, `ZUMI_HARNESS_MCP__URL` to the local Zumi API's MCP server, which serves `web_search`, and `ZUMI_HARNESS_MCP__API_URL` to the Zumi API itself, which registers runs and issues their run tokens. Without the Zumi API running, every user run ends as `tools_unavailable` once its registration tries fail; to run the agents with no MCP tools instead, remove `ZUMI_HARNESS_MCP__URL` and `ZUMI_HARNESS_MCP__API_URL` from `.env`. An `.env` made before the MCP server came keeps the unused `TAVILY_API_KEY` and `EXA_API_KEY`; add the variables to it to get search back. An `.env` made before run tokens came has the MCP server's URL without `ZUMI_HARNESS_MCP__API_URL`, which the settings refuse; add it.
2. Run `pnpm run infra:up`. It starts the collector, Postgres with pgvector on `127.0.0.1:5433` (`POSTGRES_HOST_PORT`), built the first time from `infra/postgres/Dockerfile`, Keycloak on `http://localhost:8180`, Gitea, which holds each user's wiki, on `http://localhost:3300` (`GITEA_HOST_PORT`), Hindsight on `http://127.0.0.1:8890` (`HINDSIGHT_HOST_PORT`), which `ZUMI_HARNESS_MEMORY__URL` in `.env` points at, and MLflow, which keeps every run's trace, on `http://localhost:5500` (`MLFLOW_HOST_PORT`). Postgres creates the `harness` and `hindsight` schemas and MLflow's `mlflow` database the first time its volume is made, and `[database] url` in `config.toml` points at it. A volume made before MLflow came has no `mlflow` database; make it with `docker compose exec postgres createdb -U zumi mlflow`. A volume made before Hindsight came has no `hindsight` schema; Hindsight's migrations create it and the pgvector extension when it starts. That volume was made by `postgres:17-alpine`, which the Dockerfile builds on, adding only pgvector, so its text indexes keep the collation they were built with and need no reindex. Don't run the volume on a Debian-based image such as `pgvector/pgvector:pg17`: glibc sorts text differently from Alpine's musl, so every text index, Keycloak's included, would silently return wrong rows until you `REINDEX DATABASE` each database. Hindsight's image is about 6 GB and the service uses about 1.5 GB of memory. Hindsight extracts what each retain keeps with the retain mission and `HINDSIGHT_LLM_MODEL` (`glm-5.3` by default) on the OpenAI-compatible gateway, at `AIGW_BASE_URL` with `AIGW_API_KEY`; set both in the root `.env` to the values in `apps/harness/.env`. Hindsight won't start with a model and no key, so unless both `AIGW_API_KEY` and `AIGW_BASE_URL` are set compose starts it with no model, because a key with no base URL would send the gateway key to api.openai.com (`HINDSIGHT_API_LLM_PROVIDER=none`): it keeps each user message as written, low-value ones included, makes no observations and recalls with its local embedding model. A gateway that is down when Hindsight starts only gets a warning in its log; extraction fails until the gateway is back. A root `.env` made before this has `HINDSIGHT_LLM_PROVIDER`, `HINDSIGHT_LLM_BASE_URL` and `HINDSIGHT_LLM_API_KEY`, which compose no longer reads; set `AIGW_BASE_URL` and `AIGW_API_KEY` instead.
3. Run `pnpm exec nx run harness:migrate`. It first runs `agent-runtime:migrate`, which creates the `agent_runtime` schema and the runtime's tables in the database of `AGENT_RUNTIME_DATABASE__URL` in `lib/agent-runtime/.env`, the same database as `[database] url`; `[agent_runtime] schema_name` in `config.toml` names that schema to the harness. Then it runs the harness's Alembic migrations (`uv run alembic upgrade head`), which create the `harness` schema when missing and the harness's tables, and keep their version in `harness.alembic_version`. Each run holds a Postgres advisory lock while it migrates, so two that start together migrate one after the other. Run it again after you pull a new migration. A dev database migrated before run ids became UUIDs won't upgrade, because the initial migration was made again with the same revision, and `harness:migrate` doesn't say so; drop its `harness` schema with `DROP SCHEMA harness CASCADE`, then migrate.
4. Run `pnpm exec nx run harness:dev`. The server listens on `127.0.0.1:8300` and creates LangGraph's tables when it starts. `GET /health` reports that it is up.

Sothoth's browser needs Node 22 or newer for `npx`, the maths check needs `node` and the `lib/mathjax-check` package's dependencies, which `pnpm install` at the repo root installs, and its wiki needs `git` and `git-lfs` on the `PATH` (`brew install git-lfs` on macOS). Without `git-lfs`, a run fails to check out a wiki that holds an image and goes on without the wiki.

### The wiki

The research agent reads and edits each user's wiki, a private repo on Gitea (see [the wiki](../architecture/overview.md#wiki)). The harness gets each run's repo and token from the Zumi API's `POST /api/wiki-tokens`, which also creates the repo, so it needs no Gitea settings of its own. When it gives none, the run logs "the run runs without the wiki" and the research agent has no wiki. The Zumi API needs a Gitea admin to create users' repos: make it as [its getting-started page](../../../zumi-api/docs/development/getting-started.md#wiki) says.

Each run keeps its checkout and its search index under `[wiki] dir`, a folder in the system's temporary folder by default, and removes them when it ends. The research agent's commits name it `[wiki] author_name` and `author_email`, with the message `[wiki] commit_message`. A line counts as the research agent's only when its commit has both, so changing either makes the lines committed under the old ones the user's, which the research agent then never changes. A run is sent back at most `[wiki] max_save_repairs` times, 2 by default, to fix pages that fail a check of the save, such as a change other than an added block to a page the user wrote in; after that the save fails and the run ends with an error. git and `git-lfs` get none of the harness's environment but `PATH`, `HOME`, `LANG` and the variables `[wiki] git_env` names, none by default. Behind a proxy or with a CA of your own, name the ones git needs there, such as `git_env = ["HTTPS_PROXY", "NO_PROXY", "SSL_CERT_FILE"]`, or set `ZUMI_HARNESS_WIKI__GIT_ENV='["HTTPS_PROXY"]'`.

To call an agent, get a token for `zumi-harness` from the realm, the way the channel service will: sign in as `zumi-app` and exchange the token as `zumi-channel` for the `zumi-harness` audience. Ask Sothoth for a `note` thread with `"subject"` or a new `research` one, or Zumi for your `general` thread, then run on it:

```bash
THREAD_ID=$(curl -s http://127.0.0.1:8300/threads \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"kind": "note", "subject": "kamal"}' | jq -r .id)
curl -N http://127.0.0.1:8300/runs \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"threadId": "'"$THREAD_ID"'", "runId": "'"$(uuidgen)"'", "messages": [{"id": "1", "role": "user", "content": "Hi"}]}'
curl http://127.0.0.1:8300/threads/$THREAD_ID/messages \
  -H "Authorization: Bearer $TOKEN"
```

Zumi takes the same body on your `general` thread from `POST /threads`, with `"forwardedProps": {"mode": "research"}`: `normal` (the default), `research` or `deep_research`. Only Zumi reads the mode. Zumi gets the MCP server's tools but `web_search`, and Sothoth gets `web_search` once it reads `find-sources`, from the Zumi API at `ZUMI_HARNESS_MCP__URL`, with `KEYCLOAK_HARNESS_CLIENT_SECRET`, which is `dev-zumi-harness-secret` with the realm's local development values. The harness registers each run with the Zumi API at `ZUMI_HARNESS_MCP__API_URL`, trying again after a network error or a 5xx answer up to `[zumi_api] register_attempts` (3) times and ending a run it can't register as `tools_unavailable`, and calls the MCP server with the run's tokens, fetching a new one `[mcp] renew_before_s` seconds (30 by default) before the last expires (see [run tokens](../architecture/overview.md#run-tokens)); the Zumi API refuses a run of a user it holds no offline token for, which it keeps once the user signs in through its `POST /api/auth/session`. Start the Zumi API as its own `docs/development/getting-started.md` says.

`GET /threads` lists your threads, newest first, a page at a time with `limit` (default 50, at most 100) and `offset`.

Research is quick or deep (see [research limits](../architecture/overview.md#research-limits)). In `normal` mode Zumi picks: deep research when you ask for it or the question has several separate parts or needs many sources, quick research otherwise. `research` mode is always quick and `deep_research` mode always deep. `[quick_research]` in `config.toml` caps one quick question's searches (`max_searches`, 3), page reads (`max_page_reads`, 5) and seconds (`max_s`, 120); `[deep_research] max_s` (1800) caps one deep research job, `max_subagents` (5) the researchers it gives its sub-questions to, one each, and `subagent_max_searches` (10) and `subagent_max_page_reads` (15) each researcher's searches and page reads. `[spend] run_limit` (1.0) caps what one run may cost, Zumi's own calls included, and `[spend] daily_limit` (5.0) what one user's runs may spend in a UTC day before research stops, unless the user set `runLimit` or `dailyLimit` with `PUT /preferences`. Both are checked while a run goes, priced per model by `[spend.prices]`, which must name every model `[models]` offers. The prices there are placeholders; set them to your providers' prices. A quick answer that stopped at a limit comes after the `CUSTOM` event `research_stopped_at_limit`; send the same question again in `deep_research` mode to keep going.

Zumi may ask before it changes something for you, such as sending an email (see [approvals](../architecture/overview.md#approvals)): the run ends with an `interrupt` outcome, and `GET /approvals?thread_id=<id>` lists the action with its `id` and, when the request has the header `A2UI-Renderer-Capabilities: {"1.0":{"supportedCatalogIds":["zumi-cards"]}}`, its card, which shows the question of the account's provider when that asks too. Answer it by posting a run with `resume`, or send a message with `forwardedProps` `{"approval": <id>}`. `[approvals] expires_after` (`PT24H`) is how long it waits, and `check_family` and `check_model` (`glm` `glm-5.3`) name the model that checks each action. Without the gateway that check fails, and Zumi asks about every action. `PUT /preferences` with `{"approvals": "ask"}` or `"always_approve"` turns the check off.

In `deep_research` mode Zumi starts deep research in the background and answers at once. Its plan waits for you: `GET /deep-research` lists your deep research that waits or runs, with each one's `threadId` and `runId`. Start, edit, change or discard the plan with LangChain's decision as the resume payload, for the listed `interruptId`. `[deep_research] max_rounds` (3 by default) caps its rounds, and `[deep_research] max_plan_refusals` (3) the plans the research agent may propose that fail their checks before the research ends with no plan, as an error with code `plan_refused`. A research run with your wiki writes its report into the plan's note; one without it writes no note:

```sh
INTERRUPT_ID=$(curl -s http://127.0.0.1:8300/deep-research -H "Authorization: Bearer $TOKEN" \
  | jq -r --arg thread "$THREAD_ID" '.[] | select(.threadId == $thread) | .interruptId')
curl -N http://127.0.0.1:8300/runs \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"threadId": "'"$THREAD_ID"'", "runId": "'"$(uuidgen)"'", "messages": [],
       "resume": [{"interruptId": "'"$INTERRUPT_ID"'", "status": "resolved", "payload": {"type": "approve"}}]}'
```

Zumi hears in its general thread when the plan waits and when the research ends, with at most `[deep_research] max_report_chars` (20000) characters of the report. A message you send Zumi while it is being told takes the thread from that wake run, which goes back to the queue and runs after it; Zumi's `cancel_async_task` waits up to `[runs] cancel_wait_s` (20) seconds for the task's run to end. Wakes wait in the Postgres table `outbox` (see [deep research](../architecture/overview.md#deep-research)). A wake that finds Zumi's thread busy waits for Zumi's run to end, however long it takes, and then runs. A wake whose run can't be created is tried again after `[runs] wake_retry_s` (30) seconds. Once created, a wake is a run like any other: it resumes after a crash and goes back to the queue after a brief database error. NATS JetStream tells the channel service that a wake run started (see [Outbox and NATS](../architecture/overview.md#outbox-and-nats)): `pnpm run infra:up` starts a NATS server with JetStream on `127.0.0.1:4222` (`NATS_HOST_PORT`), which `ZUMI_HARNESS_NATS__URL` in `.env` points at; set `ZUMI_HARNESS_NATS__CREDENTIALS` to a `.creds` file for Synadia Cloud. Without `ZUMI_HARNESS_NATS__URL` wakes still run and the `outbox` table keeps every message to other services unsent.

The harness runs only the last user message in `messages`. A body without one gets 422 and nothing is recorded.

The run goes on when `curl` stops. To pick it up again, send the same body with the id of the last event you got, or ask for its events:

```bash
curl -N http://127.0.0.1:8300/runs/$RUN_ID/events \
  -H "Authorization: Bearer $TOKEN" \
  -H "Last-Event-ID: 41"
curl -X POST http://127.0.0.1:8300/runs/$RUN_ID/cancel \
  -H "Authorization: Bearer $TOKEN"
```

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

The research agent reads sources with `fetch_source` (see [sources](../architecture/overview.md#sources)). Web pages, GitHub files, arXiv's HTML and YouTube captions are read in the harness's process and need nothing else. PDFs, Word documents, and pages that show no text until JavaScript runs, are read in the `zumi-extract` sandbox, so they need `E2B_API_KEY` and that template; rendering a page also needs `[sandbox] internet = true`. `[sources]` in `config.toml` sets the download timeout and size limit, which also bounds what the sandbox gives back, the User-Agent, how much of a source one answer shows, the longest piece of a paragraph pySBD splits at once, the sandbox's time limits, how long Chromium lets a page's scripts run, whether Docling reads formulas, the caption languages, and the most bytes and pages a file the user uploads may have (`upload_max_bytes` and `upload_max_pages`).

The ledger is the `research_sources`, `research_source_versions`, `research_snapshots` and `research_reads` tables, which `harness:migrate` creates. The raw files go to the Zumi API's `PUT /api/sources/<sha256>`, which needs a bucket (see [the Zumi API's source files](../../../zumi-api/docs/development/getting-started.md#source-files)): without one each read logs "the source's raw file was not kept".

A file the user uploads reaches the research agent as `[name](asset:<sha256>)` in their message, and `fetch_source` fetches it from the Zumi API's `GET /api/uploads/<sha256>` with the run's token (see [uploads](../architecture/overview.md#uploads)). The Zumi API keeps uploads in the same bucket as the raw files, so without one the app says that the file couldn't be uploaded. A picture comes as `![name](asset:<sha256>)` and is shown to the agents' models (see [pictures](../architecture/overview.md#pictures)): `[pictures]` in `config.toml` sets the biggest one and how many a model sees at once.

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

### Diagrams

The research agent draws a note's diagrams with its drawer (see [diagrams](../architecture/overview.md#diagrams)), which runs on the `drawer` agent's model in `config.toml`, `openai` `gpt-6-luna` by default, and draws in the `zumi-draw` sandbox, so it needs `E2B_API_KEY` and that template. Without the key the research agent isn't offered `draw_diagram`, and draws Mermaid diagrams instead. `[diagrams]` in `config.toml` sets how long one drawing or Graphviz layout may take in the sandbox (`render_timeout_s`), the largest drawing it may hand back (`max_bytes`), how many drawings the drawer may render for one diagram before the fallbacks take over (`max_renders`), and how many questions it may ask about one diagram's spec in a run (`max_questions`).

The tests draw with a stand-in sandbox that answers with drawings draw.io made, kept in `tests/infrastructure/diagrams/fixtures/`. To make one again, or check the render script against draw.io, run `sandbox/drawio_render.py` with Playwright, on draw.io's web app unpacked from its release's `draw.war`: `uv run --with playwright python sandbox/drawio_render.py <draw.io folder> <diagram.xml> <rendered.json>`.

### Maths and plots

The research agent checks every equation it adds to a note with MathJax 4.1.3, the version Obsidian renders with, in a Node process (see [maths and plots](../architecture/overview.md#maths-and-plots)). It needs `node` on the `PATH` and the `lib/mathjax-check` package, whose MathJax `pnpm install` at the repo root installs from the root `pnpm-lock.yaml`. Without them every save that adds maths fails. `[maths]` in `config.toml` sets how long Node may take to render one save's or one scene's maths (`timeout_s`), how long one piece of maths may be (`max_chars`) and how many pieces one page may add at once or one scene hold (`max_per_page`). It draws plots and maths animations in the `zumi-visuals` sandbox (see [maths and plots](../architecture/overview.md#maths-and-plots)), so `draw_plot` and `animate_maths` need `E2B_API_KEY`, that template and the wiki; the sandbox never gets the internet. `[visuals]` in `config.toml` sets how long one drawing may take, how big it may be and how long an animation may last. `sandbox/visuals_style.toml` holds the colours, font, frame and frame rate both share.

The visuals tests use a stand-in sandbox. Some run the sandbox's own scripts in a Docker container instead of E2B, when `ZUMI_HARNESS_TEST_VISUALS_CONTAINER` names a running container with Manim and matplotlib:

```bash
printf 'FROM manimcommunity/manim:v0.22.1\nUSER root\nRUN /opt/venv/bin/python -m pip install --no-cache-dir matplotlib==3.11.2\nUSER manimuser\n' \
  | docker build -t zumi-visuals -
docker run -d --name visuals --entrypoint sleep zumi-visuals infinity
ZUMI_HARNESS_TEST_VISUALS_CONTAINER=visuals uv run pytest tests/infrastructure/visuals
```

### Refreshing sources

The job `check-sources` checks each cited source that is due (see [Jobs](#jobs)), and when one has new text, or a run reads new text, a version is added and a `citations.refresh` message goes to the outbox for each user citing an older version. The job `retry-refreshes` sends a user's again each day until a refresh run finishes it (see [refreshing sources](../architecture/overview.md#refreshing-sources)). The Zumi API reads `citations.refresh` and starts each refresh run as the user. Without it, start one yourself with a user's token, the same one the agents take:

```bash
THREAD_ID=$(curl -s http://127.0.0.1:8300/threads \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"kind": "background", "subject": "source_refresh"}' | jq -r .id)
curl -N http://127.0.0.1:8300/runs \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"threadId": "'"$THREAD_ID"'", "runId": "'"$(uuidgen | tr A-Z a-z)"'", "forwardedProps": {"refresh": "'"$SOURCE_ID"'"}, "messages": [{"id": "1", "role": "user", "content": "Refresh the notes"}]}'
```

`SOURCE_ID` is the source's id in `harness.research_sources`. To check a source now rather than when it is due, make its check due and run `check-sources`:

```sql
UPDATE harness.research_source_checks SET next_check_at = now()
WHERE source_id = '<source id>';
```

`[source_refresh]` in `config.toml` sets the days from a run citing a source to its first check (`first_check_days`), the most days between two checks (`max_check_days`), the model tokens one user's refresh runs may use in a UTC day (`daily_repair_tokens`), how many times a refresh run sends the model back to fix claims still citing an old snapshot before it highlights them (`max_repairs`), and how many times one user's refresh is sent again, once a day, while no refresh run finished it (`max_refresh_retries`). `[research]` sets how many days an uncited read is kept after its run ends (`uncited_keep_days`) before the job `delete-uncited-reads` deletes it. A refresh run needs the wiki, so it needs the Zumi API's wiki tokens; without them it answers that it has no wiki and changes nothing.

### Jobs

The harness's cleanup jobs are commands that do what is due once and exit, with 1 when some of it failed. Nothing in the server starts them. Run one from `apps/harness`:

```bash
uv run python -m src.jobs check-sources
```

| Command                  | Schedule            | What it does                                                                   |
| ------------------------ | ------------------- | ------------------------------------------------------------------------------ |
| `check-sources`          | `0 * * * *`         | Checks the cited sources that are due for new text                             |
| `retry-refreshes`        | `5 0 * * *`, in UTC | Sends the source refreshes no run finished again; they are due at midnight UTC |
| `release-expired-pauses` | `*/15 * * * *`      | Lets the runs queued behind a card nobody answered in time start               |
| `delete-uncited-reads`   | `0 */6 * * *`       | Deletes old uncited reads, then the sources and snapshots nothing points to    |

On Kubernetes, give each a `CronJob` with that `schedule`, `timeZone: Etc/UTC`, the harness's image and environment and `command: ["python", "-m", "src.jobs", "<name>"]`. Until then, any cron on the host does, such as this crontab for Docker Compose on a host whose clock is in UTC:

```text
0 * * * * cd /path/to/zumi && docker compose --profile apps exec -T harness python -m src.jobs check-sources
5 0 * * * cd /path/to/zumi && docker compose --profile apps exec -T harness python -m src.jobs retry-refreshes
0 */6 * * * cd /path/to/zumi && docker compose --profile apps exec -T harness python -m src.jobs delete-uncited-reads
*/15 * * * * cd /path/to/zumi && docker compose --profile apps exec -T harness python -m src.jobs release-expired-pauses
```

Two that run at once share the work, so an overlap is safe. `check-sources` and `retry-refreshes` write `citations.refresh` messages to the outbox, which a running harness sends (see [job commands](../architecture/overview.md#job-commands)).

### The completion gate

The research agent's answer reaches the client only after the completion gate checks it (see [the completion gate](../architecture/overview.md#the-completion-gate)). `[completion_gate]` in `config.toml` sets how many lines one citation may name (`max_cited_lines`), how often an answer is sent back to fix its failing claims (`max_repairs`), how many claims one answer sends the support model at once (`max_concurrent_checks`), how many claims and characters an answer may hold to be checked at all (`max_claims` and `max_answer_chars`), the support model (`support_family` and `support_model`), which must be one `[models]` offers, and the most tokens one support check may write (`support_max_tokens`). The default, `glm` `glm-5.3`, runs through the gateway, so it needs `AIGW_BASE_URL` and `AIGW_API_KEY` in `.env`. Without them the support check can't run, the harness logs "the support check failed", and every claim that passes the code checks is listed in the answer's first paragraph, under "Couldn't verify:", and shown followed by `[unverified]` unless it is a fenced code block. To check claims with a model you have a key for, set the family and model, such as `ZUMI_HARNESS_COMPLETION_GATE__SUPPORT_FAMILY=openai` and `ZUMI_HARNESS_COMPLETION_GATE__SUPPORT_MODEL=gpt-6-luna`.

A deep research report the gate let through is then graded against a rubric (see [grading](../architecture/overview.md#grading)) by the judge `[deep_research] grader` names among the `[[judges]]` tables, `deep_research_grader` on `glm` `glm-5.3`, at most `[deep_research] max_grades` times. It runs through the gateway too; without it it can't run, the harness logs "RubricMiddleware grader failed", and the report is shown as the gate left it, with any item an earlier grade found missing listed under "Couldn't verify:". A judge of the research agent's family is refused when the settings load. Remove `grader` to leave reports ungraded.

The gate also asks Crossref's public REST API whether each cited DOI is retracted (see [retractions](../architecture/overview.md#retractions)). `[crossref]` sets its address (`url`), how long one lookup may take (`timeout_s`), how many run at once (`max_connections`) and which update types count as a retraction (`retraction_types`). It needs no key and sends the `[sources] user_agent`. Without a network to reach it, the harness logs "the retraction lookup failed", and each claim citing a source with a DOI is listed under "Couldn't verify:".

The gate's tests use a stand-in support check. The gate's tests use a stand-in Crossref too, and `tests/clients/test_crossref.py` checks `crossref_retracted` against a local stand-in of its API. `tests/agents/sothoth/test_check_support.py` also asks the configured support model about one supported and one unsupported claim when `ZUMI_HARNESS_TEST_LIVE_MODELS` is set, with the model's keys in `.env`, and skips that test otherwise. CI sets stand-in gateway values, so a test can't use them to tell whether a real model answers.

## Evals

The harness traces every run to the MLflow server at `MLFLOW_TRACKING_URI`, which `.env.example` sets to the local `mlflow` service, in the `[evals] experiment` experiment (see [evals](../architecture/overview.md#evals)). Open `http://localhost:5500` to read the traces. Leave `MLFLOW_TRACKING_URI` empty to trace nothing. The tests trace to an MLflow store in a SQLite file of their own and never read `MLFLOW_TRACKING_URI`.

To rate one of your runs' answers as the client will, send a thumbs up or down with an optional comment; a thumbs-down puts the run's trace in the `failures` review queue:

```bash
curl -X POST http://127.0.0.1:8300/runs/$RUN_ID/feedback \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"rating": "down", "comment": "It missed the question."}'
```

The eval commands run with the `evals` dependency group, which `uv sync --all-packages --all-groups` installs, against the MLflow server at `MLFLOW_TRACKING_URI`. The eval judges and `draft` run on one model of their own, not the app's: set `EVALS_MODEL_BASE_URL` to an OpenAI-compatible endpoint, `EVALS_MODEL_API_KEY` to its key and `EVALS_MODEL_NAME` to the model in `.env`. To start the online judges once they are set, with an `https` `EVALS_MODEL_BASE_URL`:

```bash
cd apps/harness
uv run python -m src.evals judges sync
```

It starts only judges calibrated on their current model and prompt: label at least 50 traces in MLflow with feedback named after the judge, then run `uv run python -m src.evals calibrate answered`. Run both again after changing a judge's prompt or `EVALS_MODEL_NAME`; `judges stop` stops them. Set `MLFLOW_CRYPTO_KEK_PASSPHRASE` in `.env` to your own passphrase before the first sync anywhere but your own machine, since the server encrypts `EVALS_MODEL_API_KEY` with it and can't read keys saved under another one.

To draft the grid's 20 cases, read and fix them, then add them to the evaluation dataset:

```bash
uv run python -m src.evals draft grid.jsonl
uv run python -m src.evals seed grid.jsonl
```

Each line of a cases file is one case, such as `{"case_id": "drb-1", "question": "…", "mode": "deep", "must_say": ["…"], "forbidden_sources": ["https://…"], "origin": "deepresearch-bench"}`. Edit cases afterwards in MLflow's dataset view.

The release gate asks a running harness as a realm client with a service account. Make a confidential Keycloak client with only the service account flow on and an audience mapper for the harness's `[auth] audience`, then set `EVALS_KEYCLOAK_CLIENT_ID` and `EVALS_KEYCLOAK_CLIENT_SECRET` to the client. The eval commands get its tokens at `EVALS_KEYCLOAK_TOKEN_URL`, or `[auth] token_url` without it, and ask the harness at `EVALS_HARNESS_URL`. Set `EVALS_KEYCLOAK_CLIENT_ID` on the harness being asked too: it runs a run marked as an eval only for that client. Then:

```bash
uv run python -m src.evals gate --report report.md
```

To see how often the checker of [approvals](../architecture/overview.md#approvals) is wrong after changing its model, its instructions or `approval_policy.yaml`, run the actions whose right answer is known. It calls `[approvals] check_model` once for each of them:

```bash
uv run python -m src.evals approvals
```

### Eval workflows

`evals-gate.yml` runs the release gate when started by hand. Add these repository secrets:

| Secret                         | What                                                |
| ------------------------------ | --------------------------------------------------- |
| `MLFLOW_TRACKING_URI`          | The MLflow server                                   |
| `MLFLOW_TRACKING_TOKEN`        | Its bearer token, when it asks for one              |
| `EVALS_MODEL_BASE_URL`         | The OpenAI-compatible endpoint the eval judges call |
| `EVALS_MODEL_API_KEY`          | Its key                                             |
| `EVALS_KEYCLOAK_CLIENT_ID`     | The Keycloak client the eval commands sign in as    |
| `EVALS_KEYCLOAK_CLIENT_SECRET` | Its secret                                          |

And these repository variables: `EVALS_MODEL_NAME` (the model the eval judges run on), `EVALS_HARNESS_URL` (the harness to ask), `EVALS_KEYCLOAK_TOKEN_URL` (Keycloak's token endpoint) and optionally `EVALS_RUNNER` (a self-hosted runner label when the harness and MLflow aren't reachable from GitHub's runners). Turn the workflow off with GitHub's Disable workflow or `gh workflow disable`.

## Several processes

Run as many harness processes as you like on one Postgres, such as `[app] workers` above 1 or several replicas. Each one starts its own agent runtime, and its workers lease runs from the queue all processes share. A worker renews its lease every `leases.heartbeat` (10s), and the runtime gives the runs of a process that stopped renewing for `leases.dead_after` (30s) to another process, looking for them every `leases.sweep_interval` (15s); set these in `[agent_runtime] overrides` (see [runs and recovery](../architecture/overview.md#runs-and-recovery)). A process that shuts down waits up to 25 seconds for its runs, and a run still going resumes on another process. The outbox's messages, wakes included, are held the same way with `[runs] heartbeat_s` and `[runs] dead_after_s`. Processes reach each other through Postgres, so they need no other network between them.

Each process works on at most `[runs] max_workers` runs at once. A run that finds every process full waits as `pending` until a worker frees up. A process holds up to 31 Postgres connections with the default settings, 21 of the harness's own and 10 of its agent runtime's, so size `max_connections` for that many per process (see [connections and limits](../architecture/overview.md#connections-and-limits)).

While clients are reading a run, uvicorn waits for their connections before it shuts the app down, so a process with readers hands its runs over only once they leave or uvicorn stops waiting.

## In Docker Compose

`docker-compose.yaml` runs the harness under the `apps` profile, and the root `docker-compose.yaml` includes it. It waits for Postgres and Keycloak, but not for Hindsight, which is optional: until Hindsight answers at `hindsight:8888`, each turn logs that recall and retain failed and goes on without memories. It points `ZUMI_HARNESS_DATABASE__URL` at `postgres:5432` with the root `POSTGRES_*` variables, fetches the realm's keys from `keycloak:8080`, calls the Zumi API and its MCP server at `zumi-api:8000` and sends traces to `otel-collector:4318` (`OTLP_ENDPOINT`) when tracing is on. Build the image with `pnpm exec nx run harness:build`.

The one-shot `agent-runtime-migrate` service runs `agent-runtime migrate` and the one-shot `harness-migrate` service runs `alembic upgrade head`, both in the same image, once Postgres is healthy. `harness` starts only after both exit successfully, so `docker compose --profile apps up` applies new migrations before every start.

The image's first stage builds the agent runtime's wheel from `lib/agent-runtime` with Rust and `SQLX_OFFLINE=true`, so it checks the runtime's queries against the checked-in `.sqlx/` and needs no database. The Cargo workspace's other members are copied in only so that Cargo can read the workspace.

The image has `git` and `git-lfs` for the wiki, and Node with MathJax for the maths check, both copied from `node:24-bookworm-slim`, which is built for amd64 and arm64. It has no `npx`, so Sothoth can't start Playwright MCP inside it, and `[browser]` can't be switched to a running Playwright MCP server from the environment yet. Run the harness locally to use the browser.

## Migrations

To change a table, edit its model in `src/features/<feature>/models.py`, then run `uv run alembic revision --autogenerate -m "<what changed>"` in `apps/harness` and check the new file in `migrations/versions/`. `uv run alembic check` says whether the models and the migrations still match. Alembic manages only the tables of the models `src/db/models.py` imports; LangGraph creates its own.

The `Migrations` GitHub workflow runs `alembic upgrade head`, `alembic check`, `alembic downgrade base` and `alembic upgrade head` against a fresh Postgres, then the `postgres` tests. To do the same locally without touching the `harness` schema, point `ZUMI_HARNESS_DATABASE__SCHEMA_NAME` at a scratch schema and drop it afterwards.

## Checks

From `apps/harness`: `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright` and `uv run pytest`, or `pnpm exec nx run-many -t lint format:check typecheck test` from the root.

Tests need no database or Keycloak. They make their own RSA key and serve its JWKS from a local HTTP server. Tests marked `postgres` run only when `ZUMI_HARNESS_TEST_DATABASE_URL` points at a Postgres, for example:

```bash
ZUMI_HARNESS_TEST_DATABASE_URL=postgresql+psycopg://zumi:zumi@127.0.0.1:5433/zumi uv run pytest -m postgres
```

Tests marked `nats`, the outbox tests, also need a NATS server with JetStream at `ZUMI_HARNESS_TEST_NATS_URL`, such as the one `pnpm run infra:up` starts (`nats://127.0.0.1:4222`); each makes streams of its own there and deletes them. Each of those tests works in a schema of its own and drops it. The recovery tests start two or three apps on that schema, one standing in for a replica that dies or shuts down mid-run, with a tool that waits until the test lets it answer. Readers in those tests look again only after 30 seconds, so a test that follows a run within its time limit passes only when `NOTIFY` works.

The wiki tests run against a bare git repo, and against Gitea too when `ZUMI_HARNESS_TEST_GITEA_URL` points at one and `ZUMI_HARNESS_TEST_GITEA_ADMIN` holds an admin's `user:password`; each makes a user and repo of its own there and removes them. With the local Gitea and the Zumi API's admin:

```bash
ZUMI_HARNESS_TEST_GITEA_URL=http://127.0.0.1:3300 ZUMI_HARNESS_TEST_GITEA_ADMIN=zumi-admin:<password> uv run pytest tests/agents/sothoth/test_wiki.py
```

Tests that call a real Hindsight run only when `ZUMI_HARNESS_TEST_HINDSIGHT_URL` points at one, such as `http://127.0.0.1:8890`. Each works in a bank of its own and deletes it, but one uses the test user's fixed id, so don't point it at a Hindsight that holds that user's memories. pytest's header names the Hindsight and its retain extraction mode, read from a bank it makes and deletes, or says `unreachable` when Hindsight doesn't answer. The mode does not say whether a model was called. Against a Hindsight compose started with no model, the tests prove recall, isolation, edits, invalidation and poisoning, but not what a model extracts or skips.
