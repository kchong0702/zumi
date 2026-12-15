# Running the harness

The harness needs Postgres for its threads, runs, events, transcript, usage and LangGraph checkpoints, and Keycloak for the tokens every request carries. Read [the architecture overview](../architecture/overview.md#what-postgres-keeps) for what each table holds.

## Locally

1. From the repository root, run `pnpm run bootstrap` once. It syncs the uv workspace, which holds the harness, and copies `apps/harness/.env.example` to `apps/harness/.env`. Fill in the model keys you have. It sets `KEYCLOAK_HARNESS_CLIENT_SECRET` to the realm's development value, `ZUMI_HARNESS_MCP_HUB__URL` to the local Zumi API's MCP hub, which serves `web_search`, and `ZUMI_HARNESS_MCP_HUB__API_URL` to the Zumi API itself, which registers runs and issues their run tokens; without the Zumi API running, the agents run without the hub's tools. An `.env` made before the hub came keeps the unused `TAVILY_API_KEY` and `EXA_API_KEY`; add the variables to it to get search back. An `.env` made before run tokens came has the hub's URL without `ZUMI_HARNESS_MCP_HUB__API_URL`, which the settings refuse; add it.
2. Run `pnpm run infra:up`. It starts the collector, Postgres on `127.0.0.1:5433` (`POSTGRES_HOST_PORT`), Keycloak on `http://localhost:8180`, Gitea, which holds each user's wiki, on `http://localhost:3300` (`GITEA_HOST_PORT`), and MLflow, which keeps every run's trace, on `http://localhost:5500` (`MLFLOW_HOST_PORT`). Postgres creates the `harness` schema and MLflow's `mlflow` database the first time its volume is made, and `[database] url` in `config.toml` points at it. A volume made before MLflow came has no `mlflow` database; make it with `docker compose exec postgres createdb -U zumi mlflow`.
3. Run `pnpm exec nx run harness:migrate`. It runs the harness's Alembic migrations (`uv run alembic upgrade head`), which create the `harness` schema when missing and the harness's tables, and keep their version in `harness.alembic_version`. Each run holds a Postgres advisory lock while it migrates, so two that start together migrate one after the other. Run it again after you pull a new migration.
4. Run `pnpm exec nx run harness:dev`. The server listens on `127.0.0.1:8300` and creates LangGraph's tables when it starts. `GET /health` reports that it is up.

Sothoth's browser needs Node 22 or newer for `npx`, and its wiki needs `git` and `git-lfs` on the `PATH` (`brew install git-lfs` on macOS). Without `git-lfs`, a run fails to check out a wiki that holds an image and goes on without the wiki.

### The wiki

The research agent reads and edits each user's wiki, a private repo on Gitea (see [the wiki](../architecture/overview.md#wiki)). The harness gets each run's repo and token from the Zumi API's `POST /api/wiki-tokens`, which also creates the repo, so it needs no Gitea settings of its own. That endpoint is #60 and isn't built yet: until it is, every run logs "the run runs without the wiki" and the research agent has no wiki. The Zumi API needs a Gitea admin to create users' repos; make one in the local Gitea with:

```bash
docker compose exec -u git gitea gitea admin user create --admin \
  --username zumi-admin --password <password> --email zumi-admin@zumi.invalid \
  --must-change-password=false
```

Each run keeps its checkout and its search index under `[wiki] dir`, a folder in the system's temporary folder by default, and removes them when it ends. The research agent's commits name it `[wiki] author_name` and `author_email`, with the message `[wiki] commit_message`. A line counts as the research agent's only when its commit has both, so changing either makes the lines committed under the old ones the user's, which the research agent then never changes. A run is sent back at most `[wiki] max_save_repairs` times, 2 by default, to fix pages that fail a check of the save, such as a change other than an added block to a page the user wrote in; after that the save fails and the run ends with an error. git and `git-lfs` get none of the harness's environment but `PATH`, `HOME`, `LANG` and the variables `[wiki] git_env` names, none by default. Behind a proxy or with a CA of your own, name the ones git needs there, such as `git_env = ["HTTPS_PROXY", "NO_PROXY", "SSL_CERT_FILE"]`, or set `ZUMI_HARNESS_WIKI__GIT_ENV='["HTTPS_PROXY"]'`.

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

## Sandboxes

Runs execute code, and browse with `[browser] transport = "e2b"`, in E2B sandboxes (see [sandboxes](../architecture/overview.md#sandboxes)). Development and production both use hosted E2B for now:

1. Put the E2B team's key in `.env` as `E2B_API_KEY`.
2. Run `pnpm exec nx run harness:sandbox-templates` once, and again after changing `src/clients/sandbox_templates.py`. It builds the `zumi-code`, `zumi-browser` and `zumi-extract` templates on E2B. `zumi-extract` downloads Docling's models from Hugging Face while it builds, so a build that hits Hugging Face's rate limit (429) fails; build it again later.
3. Without `[sandbox.egress]`, sandboxes have no internet. To give them the internet, run the egress proxy on a Linux host of its own, with a public address E2B can reach and a DNS name, such as `egress.example.com`:
   1. Get a certificate for that name from a public CA, such as Let's Encrypt with certbot, and put it in a folder as `tls.crt`, with its chain, and `tls.key`. E2B checks it against the public CAs and never falls back to plain text.
   2. Start 3proxy and ghostunnel, which ends TLS in front of 3proxy's SOCKS5 port, with a long random password:

      ```bash
      ZUMI_HARNESS_SANDBOX__EGRESS__PASSWORD=<password> SANDBOX_EGRESS_TLS_DIR=<certificate folder> \
        SANDBOX_EGRESS_SOCKS_BIND=0.0.0.0 docker compose -f apps/harness/egress/docker-compose.yaml up -d
      ```

      ghostunnel reads the certificate again every hour, so a renewed one needs no restart. On Docker Desktop for macOS, ghostunnel's landlock sandbox can't read a bind-mounted folder, so run it on Linux.

   3. Point the harness at it, with the same password in its `.env` as `ZUMI_HARNESS_SANDBOX__EGRESS__PASSWORD`. E2B connects over TLS unless you set `tls = false`, which is only for a proxy E2B reaches over a private link:

      ```toml
      [sandbox.egress]
      kind = "socks5"
      address = "egress.example.com:1080"
      ```

   Give the proxy its host to itself. 3proxy refuses private addresses but not the host's own public one, so a sandbox can reach anything else the host serves on ports 80 and 443, and with `http` egress E2B lets a sandbox reach every port on the proxy's address.

A self-hosted E2B (e2b-dev/runtime) needs no code change: set `[sandbox] domain` to its domain, build the templates there, and use `kind = "http"` with the proxy's private IP address, such as `url = "http://10.0.0.5:3128"`, since the self-hosted runtime refuses `socks5`. Publish port 3128 only on that private network.

The tests run sandboxes against a stand-in for E2B. `tests/clients/test_sandbox_e2b.py` starts real ones, and runs only when `E2B_API_KEY` is set; its browser test needs the `zumi-browser` template built first. Its egress test also needs a running egress proxy, named by `ZUMI_HARNESS_TEST_EGRESS_ADDRESS` (`host:port`) and `ZUMI_HARNESS_TEST_EGRESS_PASSWORD`. It checks that a sandbox's HTTPS reaches the internet from the proxy host's address, and that a bare IP address, port 8080 and UDP to a server other than E2B's DNS server reach nothing.

### Sources

The research agent reads sources with `fetch_source` (see [sources](../architecture/overview.md#sources)). Web pages, GitHub files, arXiv's HTML and YouTube captions are read in the harness's process and need nothing else. PDFs, and pages that show no text until JavaScript runs, are read in the `zumi-extract` sandbox, so they need `E2B_API_KEY` and that template; rendering a page also needs `[sandbox.egress]`. `[sources]` in `config.toml` sets the download timeout and size limit, which also bounds what the sandbox gives back, the User-Agent, how much of a source one answer shows, the longest piece of a paragraph pySBD splits at once, the sandbox's time limits, how long Chromium lets a page's scripts run, whether Docling reads formulas, and the caption languages.

The ledger is the `source_reads` table, which `harness:migrate` creates. The raw files go to the Zumi API's `PUT /api/sources/<sha256>`, which is #60 and isn't built yet: until it is, snapshots have no `raw_url`, and with the Zumi API running each read logs "the source's raw file was not kept".

The sources tests use a stand-in website, YouTube and sandbox. Two run the sandbox's own steps in Docker containers instead of E2B, when `ZUMI_HARNESS_TEST_DOCLING_CONTAINER` names a running container with Docling and `ZUMI_HARNESS_TEST_CHROMIUM_CONTAINER` one with `chromium-headless-shell`:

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

### The completion gate

The research agent's answer reaches the client only after the completion gate checks it (see [the completion gate](../architecture/overview.md#the-completion-gate)). `[completion_gate]` in `config.toml` sets how many lines one citation may name (`max_cited_lines`), how often an answer is sent back to fix its failing claims (`max_repairs`), how many claims one answer sends the support model at once (`max_concurrent_checks`), how many claims and characters an answer may hold to be checked at all (`max_claims` and `max_answer_chars`), the support model (`support_family` and `support_model`), which must be one `[models]` offers, and the most tokens one support check may write (`support_max_tokens`). The default, `glm` `glm-5.3`, runs through the gateway, so it needs `AIGW_BASE_URL` and `AIGW_API_KEY` in `.env`. Without them the support check can't run, the harness logs "the support check failed", and every claim that passes the code checks is listed in the answer's first paragraph, under "Couldn't verify:", and shown followed by `[unverified]` unless it is a fenced code block. To check claims with a model you have a key for, set the family and model, such as `ZUMI_HARNESS_COMPLETION_GATE__SUPPORT_FAMILY=openai` and `ZUMI_HARNESS_COMPLETION_GATE__SUPPORT_MODEL=gpt-6-luna`.

The gate's tests use a stand-in support check. `tests/agents/sothoth/test_check_support.py` also asks the configured support model about one supported and one unsupported claim when `ZUMI_HARNESS_TEST_LIVE_MODELS` is set, with the model's keys in `.env`, and skips that test otherwise. CI sets stand-in gateway values, so a test can't use them to tell whether a real model answers.

## Evals

The harness traces every run to the MLflow server at `MLFLOW_TRACKING_URI`, which `.env.example` sets to the local `mlflow` service, in the `[evals] experiment` experiment (see [evals](../architecture/overview.md#evals)). Open `http://localhost:5500` to read the traces. Leave `MLFLOW_TRACKING_URI` empty to trace nothing. The tests trace to an MLflow store in a SQLite file of their own and never read `MLFLOW_TRACKING_URI`.

To rate one of your runs' answers as the client will, send a thumbs up or down with an optional comment; a thumbs-down puts the run's trace in the `failures` review queue:

```bash
curl -X POST http://127.0.0.1:8300/zumi/runs/$RUN_ID/feedback \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"rating": "down", "comment": "It missed the question."}'
```

The eval commands run with the `evals` dependency group, which `uv sync --all-packages --all-groups` installs, against the MLflow server at `MLFLOW_TRACKING_URI`. To start the online judges once `AIGW_BASE_URL` (an `https` address) and `AIGW_API_KEY` are set:

```bash
cd apps/harness
uv run python -m src.evals judges sync
```

It starts only judges calibrated on their current model and prompt: label at least 50 traces in MLflow with feedback named after the judge, then run `uv run python -m src.evals calibrate answered`. Run both again after changing a judge's prompt or `[[judges]]` table; `judges stop` stops them. Set `MLFLOW_CRYPTO_KEK_PASSPHRASE` in `.env` to your own passphrase before the first sync anywhere but your own machine, since the server encrypts the gateway key with it and can't read keys saved under another one.

To draft the grid's 20 cases, read and fix them, then add them to the evaluation dataset:

```bash
uv run python -m src.evals draft grid.jsonl
uv run python -m src.evals seed grid.jsonl
```

Each line of a cases file is one case, such as `{"case_id": "drb-1", "question": "…", "mode": "deep", "must_say": ["…"], "forbidden_sources": ["https://…"], "origin": "deepresearch-bench"}`. Edit cases afterwards in MLflow's dataset view.

The release gate asks a running harness as a realm client with a service account. Make a confidential Keycloak client with only the service account flow on and an audience mapper for the harness's `[auth] audience`, then set `EVALS_CLIENT_ID` and `EVALS_CLIENT_SECRET` to the client. The eval commands get its tokens at `[auth] token_url`. Set `EVALS_CLIENT_ID` on the harness being asked too: it runs a run marked as an eval only for that client. Set `OPENAI_API_KEY` to any value: MLflow refuses to call a judge's `openai:/` model without it, though the judges send `AIGW_API_KEY`. Then:

```bash
uv run python -m src.evals gate --report report.md
```

### Eval workflows

`evals-gate.yml` (by hand) and `evals-weekly.yml` run `reusable-evals.yml`. Add these repository secrets:

| Secret                      | What                                                      |
| --------------------------- | --------------------------------------------------------- |
| `MLFLOW_TRACKING_URI`       | The MLflow server                                         |
| `MLFLOW_TRACKING_TOKEN`     | Its bearer token, when it asks for one                    |
| `AIGW_BASE_URL`             | The OpenAI-compatible model gateway the judges go through |
| `AIGW_API_KEY`              | Its key                                                   |
| `EVALS_CLIENT_ID`           | The realm client the eval commands sign in as             |
| `EVALS_CLIENT_SECRET`       | Its secret                                                |
| `EVALS_DISCORD_WEBHOOK_URL` | The Discord channel webhook the weekly rerun alerts       |

And these repository variables: `EVALS_HARNESS_URL` (the harness to ask), `EVALS_TOKEN_URL` (the realm's token endpoint, for `[auth] token_url`), optionally `EVALS_JUDGES` (a JSON array that replaces `[[judges]]`, such as dated model snapshots) and `EVALS_RUNNER` (a self-hosted runner label when the harness and MLflow aren't reachable from GitHub's runners). Turn either workflow off with GitHub's Disable workflow or `gh workflow disable`.

## Several processes

Run as many harness processes as you like on one Postgres, such as `[app] workers` above 1 or several replicas. Each one works on the runs it starts, marks them alive every `[runs] heartbeat_s` seconds and takes over the runs of a process that stopped marking its runs alive for `[runs] dead_after_s` seconds, at most `[runs] sweep_s` seconds later (see [runs and recovery](../architecture/overview.md#runs-and-recovery)). A process that shuts down hands its runs over at once. Processes reach each other through Postgres `LISTEN/NOTIFY`, so they need no other network between them.

Each process works on at most `[runs] max_workers` runs at once. A run past that gets 503 with `Retry-After`, and a sweep takes over no more runs than the process has free workers for. A process holds up to 23 Postgres connections with the default settings, so size `max_connections` for that many per process (see [connections and limits](../architecture/overview.md#connections-and-limits)).

While clients are reading a run, uvicorn waits for their connections before it shuts the app down, so a process with readers hands its runs over only once they leave or uvicorn stops waiting.

## In Docker Compose

`docker-compose.yaml` runs the harness under the `apps` profile, and the root `docker-compose.yaml` includes it. It waits for Postgres and Keycloak, points `ZUMI_HARNESS_DATABASE__URL` at `postgres:5432` with the root `POSTGRES_*` variables, fetches the realm's keys from `keycloak:8080`, calls the Zumi API and its hub at `zumi-api:8000` and sends traces to `otel-collector:4318` when tracing is on. Build the image with `pnpm exec nx run harness:build`, then apply its migrations with:

```bash
docker compose run --rm --no-deps harness alembic upgrade head
```

The image has `git` and `git-lfs` for the wiki. It has no Node, so Sothoth can't start Playwright MCP inside it, and `[browser]` can't be switched to a running Playwright MCP server from the environment yet. Run the harness locally to use the browser.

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

The wiki tests run against a bare git repo, and against Gitea too when `ZUMI_HARNESS_TEST_GITEA_URL` points at one and `ZUMI_HARNESS_TEST_GITEA_ADMIN` holds an admin's `user:password`; each makes a user and repo of its own there and removes them. With the local Gitea and the admin made above:

```bash
ZUMI_HARNESS_TEST_GITEA_URL=http://127.0.0.1:3300 ZUMI_HARNESS_TEST_GITEA_ADMIN=zumi-admin:<password> uv run pytest tests/agents/sothoth/test_wiki.py
```
