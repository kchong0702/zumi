# Zumi API architecture

The Zumi API is the app's backend for everything that isn't a live run. It is written in Rust. Today it completes the app's sign-in and keeps the user's offline token, hands the harness short run tokens Keycloak issues for the user, opens the user's threads and serves their chat history and their deep research that waits or runs, read from the Zumi harness with a token exchanged for the harness, keeps the user's preferences and the tools they always allow and hands them to every run it starts, serves the MCP server, which holds the tools that need credentials, starting with web search, and reaches each user's long-term memory on Hindsight, hands each run a token for its user's wiki on Gitea and serves that wiki's notes to the app, serves how well the user knows each topic and their quizzes, and records their answers, keeps the raw files of the sources runs read, keeps the user's scheduled jobs and starts each one when it is due, starts a run that updates the user's notes when a source they cite changed, and lists the skills and MCP servers the user can add, keeps the accounts they connect, and gives their runs what they added. Usage and memory edits come later, each as its own module. Read this page before you change how the service is put together. Follow [the channel service's coding guidelines](../../../channel-service/docs/development/coding-guidelines.md) for the code itself, and [running the Zumi API](../development/getting-started.md) to start it.

```mermaid
flowchart LR
  app[Tauri app] -- "POST /api/auth/..., session token" --> auth
  app -- "GET /api/..., POST /api/threads, app token" --> history
  app -- "GET, PUT /api/preferences, app token" --> preferences
  channel[channel service] -- "GET /api/users/{userId}/settings, PUT /api/users/{userId}/always-allowed/{tool}, its own client-credentials token" --> preferences
  harness[Zumi harness] -- "PUT, DELETE /api/runs, POST /api/run-tokens" --> auth
  harness -- "MCP at /api/mcp, run token and Run-Id" --> mcp
  harness -- "POST /api/wiki-tokens" --> wiki
  harness -- "PUT /api/sources/{sha256}" --> sources
  app -- "GET /api/sources/{sha256}, app token" --> sources
  app -- "/api/uploads, app token" --> uploads
  harness -- "GET /api/uploads/{sha256}, run token and Run-Id" --> uploads
  app -- "GET /api/wiki/notes, /api/wiki/files, GET, PUT /api/experiments/{name}/files, app token" --> wiki
  app -- "GET /api/experiments, /api/experiments/{name}, POST /api/experiments/{name}/runs, POST, DELETE /api/experiments/{name}/note, app token" --> experiments
  app -- "GET /api/schedules, PATCH, DELETE /api/schedules/{id}, app token" --> schedules
  app -- "GET /api/marketplace, PUT, DELETE /api/marketplace/{id}, POST /api/marketplace/{id}/authorization, app token" --> marketplace
  app -- "GET /api/topics, GET /api/quizzes, POST /api/quizzes/{id}/answers, app token" --> learner
  app -- "GET /api/approvals, GET and DELETE /api/approvals/always-allowed, app token" --> approvals
  app -- "GET /api/usage, app token" --> usage
  subgraph api[Zumi API]
    auth[auth]
    history[history]
    mcp[mcp] --> search[search]
    mcp -- "run check" --> auth
    wiki[wiki] -- "caller and run check" --> auth
    wiki -- "a note's sources" --> history
    learner[learner] --> history
    approvals[approvals] --> history
    approvals -- "always-allowed tools" --> preferences[preferences]
    schedules -- "the run's settings" --> preferences
    refreshes -- "the run's settings" --> preferences
    usage[usage] --> history
    mcp -- "schedule tools" --> schedules[schedules]
    mcp -- "the user's skills and connected items" --> marketplace[marketplace]
    mcp -- "a fresh access token" --> connections[connections]
    marketplace -- "connect, disconnect" --> connections
    schedules -- "start a due run, how it ended" --> history
    refreshes[refreshes] -- "start a refresh run" --> history
    refreshes -- "the user's app token" --> auth
    schedules -- "the user's app token" --> auth
    experiments[experiments] --> history
    sources[sources] -- "caller and run check" --> auth
    sources --> storage[storage]
    uploads[uploads] -- "the MCP server's run check" --> mcp
    uploads --> storage
  end
  harness -- "citations.refresh" --> nats[[NATS JetStream]]
  nats -- "each message to one process" --> refreshes
  auth -- "redeem the code, refresh the offline token, revoke" --> keycloak[Keycloak realm zumi]
  history -- "JWKS, cached" --> keycloak
  mcp -- "JWKS, cached" --> keycloak
  history -- "token exchange, aud zumi-harness" --> keycloak
  history -- "GET, POST /threads, POST /runs, GET /runs/{id}, GET /threads/{id}/messages, GET /deep-research, GET /usage, GET /sources, GET /experiments, /experiments/{name}, POST /experiments/{name}/runs, POST, DELETE /experiments/{name}/note, GET /learner/topics, GET /learner/quizzes, POST /learner/quizzes/{id}/answers" --> harness
  search -- "the providers in [search] priority" --> web[search providers]
  search -- "POST /rerank" --> reranker[reranker: bge-reranker-v2-m3, cloud or TEI]
  wiki -- "admin API: repos, accounts, tokens, files" --> gitea[(Gitea: one private repo per user)]
  harness -- "git with the run's wiki token" --> gitea
  storage -- "signed PUT, HEAD and GET" --> bucket[(private S3 bucket, R2)]
  auth --> schema[(zumi_api schema: offline_tokens, sessions, run_grants, tool_idempotency_keys, schedules, schedule_runs, marketplace_installs, connected_accounts, preferences)]
  mcp --> schema
  schedules --> schema
  marketplace --> schema
  connections --> schema
  preferences --> schema
  connections -- "redeem the code, refresh, revoke" --> google[Google OAuth]
  mcp -- "MCP, the user's Google token" --> googlemcp[Gmail, Calendar and Drive MCP servers]
  mcp -- "MCP at /mcp/{userId}/, API key" --> hindsight[(Hindsight: one memory bank per user)]
```

## Modules

The crate is one Cargo package, `zumi-api`, with a library and a thin binary.

| Module          | Holds                                                                                                                                           |
| --------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| `main.rs`       | The binary: reads `.env`, loads the config, starts telemetry and runs `cli`                                                                     |
| `cli`           | `Cli`: reads a command, `migrate` or `delete-old-wiki-tokens`, and runs it, or serves without one                                               |
| `lib.rs`        | The module list and the public names                                                                                                            |
| `server`        | Builds the state and the router, starts the background loops, listens on `[app]`, serves and stops cleanly, letting open requests finish        |
| `background`    | `Background`: the tasks that run outside a request, and the signal that stops the loops among them                                              |
| `router`        | `router()`, which mounts each feature's routes on `AppState`, under `/health` and `/api`                                                        |
| `state`         | `AppState`: builds what the features share; a handler takes only the part it needs                                                              |
| `config`        | `Config` and how it loads; each section of `config.toml` is a file in `config/`, with its own checks                                            |
| `telemetry`     | The workspace crate for logs, traces and metrics                                                                                                |
| `tls`           | The TLS provider that every `reqwest` 0.13 client needs, set before the first one is built                                                      |
| `db`            | `connect`, the pool on the `zumi_api` schema, and `migrate`, which creates the schema and applies the embedded migrations                       |
| `auth`          | Sign-in, app sessions, the encrypted offline tokens, runs and the run tokens the harness gets                                                   |
| `clients`       | `clients::harness` calls the harness and answers its `Error`; `clients::storage` is the private S3 bucket of `sources` and `uploads`            |
| `domain`        | The types several modules share: `ThreadKind`, `Thread`, `NewThread`, `ApprovalMode`, `FollowUp` and a run's `Settings`                         |
| `history`       | The thread, chat history and deep research routes and their wire types                                                                          |
| `preferences`   | The user's preferences and always-allowed tools in `preferences`, their routes, the channel service's two routes and the settings each run gets |
| `learner`       | The topic level, quiz and quiz answer routes, sent to the harness through `clients::harness`                                                    |
| `experiments`   | The experiment list, details, rerun, add to note and undo routes, sent to the harness through `clients::harness`                                |
| `approvals`     | The approval list, sent to the harness through `clients::harness`                                                                               |
| `usage`         | The usage route, sent to the harness through `clients::harness`, and the always-allowed routes, served from `preferences`                       |
| `mcp`           | The MCP server at `/api/mcp`: its run check, its tools, connected and memory tools and the rerun dedupe                                         |
| `search`        | Web search: one file per provider, the reranker, the order they are asked in and the results' text                                              |
| `wiki`          | Runs' tokens for their user's wiki, its notes, files and experiments' code for the app, and the calls to Gitea                                  |
| `sources`       | The raw files of the sources runs read: keeping one for a run and sending its user to it                                                        |
| `uploads`       | The files users attach in the chat: keeping, opening and deleting one, and handing it to a run of its user                                      |
| `schedules`     | The user's scheduled jobs: their routes, when each runs next, and the loop that starts the due ones                                             |
| `refreshes`     | `Refreshes`, which reads `citations.refresh` from NATS and starts a run for each changed source a user cites                                    |
| `marketplace`   | The catalog of skills and MCP servers, what each user installed or connected, and the skills their runs get                                     |
| `connections`   | The accounts users connect: one adapter file per provider, their encrypted tokens and refreshing them                                           |
| `vault`         | The encryption of offline tokens and connected accounts' tokens                                                                                 |
| `keycloak-auth` | The workspace crate that checks app, run and service-account tokens and exchanges app tokens for the harness                                    |

## Libraries

| Need                     | Library                                                                                                                               | Also considered                                                                                                                            |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| HTTP server              | `axum` 0.8                                                                                                                            | `actix-web`, which `keycloak-auth`'s extractor doesn't support                                                                             |
| Token check              | `keycloak-auth` (on `axum-keycloak-auth`)                                                                                             | Already the workspace's crate for this                                                                                                     |
| Keycloak grants          | A typed form post per grant with `reqwest`                                                                                            | `oauth2`, which refuses an `http` revocation URL, and Keycloak is reached over `http` inside Compose                                       |
| Stored tokens            | `aes-gcm` (AES-256-GCM), `rand` for nonces                                                                                            | Postgres `pgcrypto`, which would send the key to the database with every query                                                             |
| Session tokens           | `rand` for 32 random bytes, `sha2` to store their hash                                                                                |                                                                                                                                            |
| HTTP client              | `reqwest` 0.12                                                                                                                        | The version `keycloak-auth` takes, so one client serves Keycloak and the harness                                                           |
| Proxying                 | A typed call per route with `reqwest`                                                                                                 | `axum-reverse-proxy`, which forwards bodies untouched, so the harness's error text would reach the app                                     |
| Postgres                 | `sqlx` 0.9, queries checked by the compiler                                                                                           | `tokio-postgres`, which has no pool or migrations; `diesel`, whose async support is a separate one                                         |
| Migrations               | `sqlx::migrate!`, reversible, embedded                                                                                                | `refinery`, which has no down migrations                                                                                                   |
| Commands                 | `clap`                                                                                                                                | Reading `std::env::args` by hand                                                                                                           |
| Config                   | `figment` with `dotenvy`, checked with `validator`                                                                                    | `config`, which can't refuse unknown keys; `envy` with `toml`, two passes and no merge                                                     |
| Logs, traces and metrics | `telemetry` (on `tracing` and OpenTelemetry)                                                                                          | Already the workspace's crate for this                                                                                                     |
| MCP server               | `rmcp` 3, the official Rust SDK, over streamable HTTP                                                                                 | `rust-mcp-sdk`, which is not the SDK the MCP project maintains                                                                             |
| arXiv's Atom             | `atom_syndication`                                                                                                                    | `feed-rs`, which parses every feed format; `quick-xml` with serde, which needs our own Atom types                                          |
| Search                   | One typed call per provider with `reqwest`                                                                                            | No maintained crate covers Exa, Tavily, Brave and the public sites; their own SDKs are not in Rust                                         |
| Reranking                | `bge-reranker-v2-m3` from a cloud host with Cohere's rerank API (Novita) now, Hugging Face text-embeddings-inference when self-hosted | Qwen3-Reranker, which TEI doesn't serve; closed models (Voyage, Cohere), which can't be self-hosted later                                  |
| Citations                | `regex`, for the citation markers and embeds in a note                                                                                | `pulldown-cmark`, which knows neither form and would only find the text around them                                                        |
| Catalog file             | `yaml_serde` 0.10, the YAML organisation's fork of `serde_yaml`, which `rmcp` also uses                                               | `serde_yaml`, no longer maintained; `serde-saphyr`, a second YAML parser beside `rmcp`'s                                                   |
| Connecting accounts      | A typed form post per grant with `reqwest`, in the provider's adapter                                                                 | `oauth2`, which would still leave naming the account, revoking and each provider's own parameters to us                                    |
| Users' MCP servers       | `rmcp`'s client over its `reqwest` 0.13, with `rustls` on `ring` as its other TLS clients                                             | Its default TLS, which adds `aws-lc-rs` and its C build                                                                                    |
| Next runs                | `jiff` with its own copy of the timezone database, `jiff-sqlx` for the columns                                                        | `chrono-tz`, which leaves a time a clock change skips or repeats to us                                                                     |
| Due jobs                 | A loop that leases rows with `FOR UPDATE SKIP LOCKED`                                                                                 | `apalis` with `apalis-postgres`, which keeps a second copy of each job's next time in its own queue tables                                 |
| NATS                     | `async-nats` 0.53 with `jetstream`, `nkeys` and `ring`                                                                                | The `nats` crate, which NATS deprecated for `async-nats`; an HTTP route the harness calls, which loses a change while this service is down |
| Long-term memory         | Hindsight 1.3.2 and its MCP server per bank, behind the MCP server                                                                    | MemOS; a memory store of our own                                                                                                           |
| Object storage           | `rusty-s3`, which signs S3 URLs for the service's own `reqwest` client                                                                | `aws-sdk-s3` and `object_store`, whole storage clients of their own for three requests                                                     |

## Chat history

The harness is the only store of threads, messages and deep research. The Zumi API keeps no copy: each request is checked, exchanged and sent on.

| Route                                   | Query or body                        | Harness route                       |
| --------------------------------------- | ------------------------------------ | ----------------------------------- |
| `GET /api/threads`                      | `kind`, `subject`, `limit`, `offset` | `GET /threads`                      |
| `POST /api/threads`                     | `{"kind","subject"}`                 | `POST /threads`                     |
| `GET /api/threads/{thread_id}/messages` | `before` (an RFC 3339 time), `limit` | `GET /threads/{thread_id}/messages` |
| `GET /api/deep-research`                | none                                 | `GET /deep-research`                |

| `PUT /api/preferences` | Any of the fields under Preferences below | `PUT /preferences` |
| `GET /health` | none; answers `{"status":"ok","version"}` | none |

- **Threads.** A page of the user's threads, newest first: `[{"id","kind","subject","createdAt"}]`, where `kind` is one of the harness's thread kinds: `general` (the user's one chat with Zumi), `note` (their one chat about a wiki folder, its `subject`), `research` (one deep research job) or `background` (a hidden thread for work done without them, its `subject`, such as `source_refresh`). `subject` is null on the other kinds. The harness pages with `limit` (default 50, 1 to 100) and `offset`.
- **Opening a thread.** `POST` with `{"kind":"general"}` or `{"kind":"note","subject":"Kubernetes"}` answers 200 with the thread, `{"id","kind","subject","createdAt"}`, made on first use. Asking again for `general` or the same subject answers the same thread. The `id` is the `threadId` the app sends the channel service with each message.
- **Messages.** The latest messages of one thread, oldest first: `[{"id","runId","role","content","scheduled","createdAt"}]`, where `role` is `user` or `assistant`, `content` is the text, or for a user message with pictures or files the list of AG-UI content parts, passed on as the harness sends it, and `scheduled` is true on a user message a [scheduled job](#scheduled-jobs) sent. To page back, send the oldest message's `createdAt` as `before`.
- **Deep research.** The user's deep research that waits for their OK on its plan or is going on, newest first: `[{"threadId","runId","status","question","elapsedS","steps":[{"question","status"}],"round","maxRounds","note","interruptId"}]`. `status` is `awaiting_approval`, `registering`, `pending` or `running`, and a step's `status` is `open`, `answered` or `not_found`. `steps`, `round`, `maxRounds` and `note` are null until the plan is written, and `round` is 0 until the research starts. `elapsedS` counts from the user's question. `interruptId` is set while the plan waits: the app sends it to the channel service with the user's decision. The harness reads the list from its tables on every call, so it is right after the app or a service restarts.
- **Query and body.** The service parses the query or body into types and sends only the fields the app sent. A query or body it can't parse, such as an unknown `kind`, is 422. The harness checks the ranges, such as `limit`, whether an agent runs on the `kind` and whether the `subject` is allowed, and its 422 is passed on as 422.

Errors are JSON `{"code","message"}` with a fixed message, never the harness's text, except the 401s the `keycloak-auth` extractor sends before a handler runs. The app signs in again on any 401:

- A missing or non-bearer token, or a valid token that isn't a user's (a service account's, or a `sub` that isn't a UUID), gets `WWW-Authenticate: Bearer` and no body.
- A token that fails the check (bad signature, expired, wrong audience) gets `WWW-Authenticate: Bearer error="invalid_token"` (RFC 6750 section 3.1) and `{"error":"invalid_token"}`.
- While the realm's keys can't be fetched, every request that carries a bearer token gets `WWW-Authenticate: Bearer` and an `{"error":...}` body, so a Keycloak outage asks every user to sign in again.
- A session that has ended gets `WWW-Authenticate: Bearer error="invalid_token"` and the `unauthorized` body below.

| Status | `code`                | When                                                                                                |
| ------ | --------------------- | --------------------------------------------------------------------------------------------------- |
| 401    | none                  | No bearer token, or one that fails the check or isn't a user's, or Keycloak's keys can't be fetched |
| 401    | `unauthorized`        | The token passed the check but Keycloak refuses to exchange it because the user signed out          |
| 404    | `not_found`           | A path that isn't valid UTF-8, a thread id that isn't a UUID, or a thread that isn't theirs         |
| 422    | `invalid_request`     | A query or body the service or the harness can't accept                                             |
| 502    | `harness_unavailable` | Any other exchange failure, or the harness can't be reached, times out or answers otherwise         |
| 502    | `research_not_loaded` | The same failures on `GET /api/deep-research`, with a message about the user's research             |

## Preferences

The service keeps each user's preferences in its own `preferences` table, one row per user, made on their first save. A user without a row has the defaults.

| Route                                           | Caller and credential                                    | Answers                                               |
| ----------------------------------------------- | -------------------------------------------------------- | ----------------------------------------------------- |
| `GET /api/preferences`                          | The app, app token                                       | The user's settings                                   |
| `PUT /api/preferences`                          | The app, app token, any of the fields below but the list | The user's settings, after saving those given         |
| `GET /api/users/{userId}/settings`              | The channel service, its own client-credentials token    | The user's settings                                   |
| `PUT /api/users/{userId}/always-allowed/{tool}` | The channel service, its own client-credentials token    | The tools the user always allows, after adding `tool` |

- **Settings.** One set for every chat: `{"approvals","followUp","capabilitiesOff","alwaysAllowedTools","dailyLimit"}`. `approvals` is `ask` (where Zumi asks before every action), `auto` (the default, where a checker decides which actions it asks about) or `always_approve` (where it asks only about what it always asks about, such as deleting an event). `followUp` is `queue` (the default, where a message sent while a run is busy waits for the run to end) or `steer` (where it joins the run before its next model call). `capabilitiesOff` lists what the user switched off, `research` or the ids of marketplace items, at most 100 of 1 to 100 characters each. `alwaysAllowedTools` lists the tools that no longer ask (see [Approvals](#approvals)); `PUT` doesn't take it. `dailyLimit` is the most one day may cost, in the `currency` that [`GET /api/usage`](#usage) answers: the user's own, above 0, or `[preferences] default_daily_limit` (5) when they set none. There is no limit per run.
- **Saving.** `PUT` saves only the fields it is given, under a lock per user, so two saves at once both land. A body the service can't parse or accept, such as an unknown `followUp` or a `dailyLimit` of 0, is 422 `invalid_request` and saves nothing. Unknown fields are ignored.
- **Runs.** Every run the service starts, a [scheduled job](#starting-a-due-job) or a [source refresh](#source-refreshes), carries the user's settings at the top of its AG-UI `forwardedProps`, beside what it already sends, such as `source`: `approvals`, `followUp`, `capabilitiesOff`, `alwaysAllowedTools` and `dailyLimit`, the user's or the default. The channel service gets the same settings from `GET /api/users/{userId}/settings` and puts them in every run it posts, so the harness never asks this service for them.
- **The channel service.** It calls its two routes with its own client-credentials token, checked as a service account whose `client_id` is `[preferences] channel_client_id` (`zumi-channel`), as the harness is for [run tokens](#sign-in-and-run-tokens): another caller, the harness or an app token included, is 403 `forbidden`, and a user id that isn't a UUID 404 `not_found`. `PUT .../always-allowed/{tool}` adds the tool when the user answers an action with `always_allow`, under the same lock as a save; a tool already there is left as it is, so sending it again changes nothing. A tool name with anything but letters, digits, `_` and `-` is 404 before Postgres is asked.

| Status | `code`                     | When                                                          |
| ------ | -------------------------- | ------------------------------------------------------------- |
| 422    | `invalid_request`          | A body the service can't parse or accept                      |
| 503    | `settings_not_loaded`      | Postgres can't be reached on a read                           |
| 503    | `settings_not_applied`     | Postgres can't be reached on a save                           |
| 503    | `always_allowed_not_added` | Postgres can't be reached while adding an always-allowed tool |

A missing or invalid token gets the `keycloak-auth` extractor's 401, as for [chat history](#chat-history).

## Topics and quizzes

What the user knows is the harness's learner model. The service checks, exchanges and sends each request on as for chat history, and keeps no copy.

| Route                                 | Query or body                                        | Harness route                             |
| ------------------------------------- | ---------------------------------------------------- | ----------------------------------------- |
| `GET /api/topics`                     | none                                                 | `GET /learner/topics`                     |
| `GET /api/quizzes`                    | `threadId`                                           | `GET /learner/quizzes`                    |
| `POST /api/quizzes/{quiz_id}/answers` | `[{"question","choice"}]` or `[{"question","text"}]` | `POST /learner/quizzes/{quiz_id}/answers` |

- **Topics.** Every topic the user has a level in: `[{"topic","level"}]`, where `level` is `new`, `claimed`, `known` or `fading`. The wiki doesn't record which topic a note is about, so the app shows the level of the topic named like the note's title or file name, ignoring case, and `new` without one.
- **Quizzes.** The quizzes and check questions written in one chat, oldest first: `[{"id","runId","topic","check","questions":[{"question","options","answer"}],"level"}]`. `check` is true for one optional question after an answer. `options` is empty for an open question. `answer` is null until the user answers, then `{"choice","text","right","reason"}`, so the right answer of an unanswered question never leaves the harness. `level` is null until every question has an answer, then the level the result gave the topic.
- **Quiz answers.** Records answers given outside a run, one or more at a time, and answers `[{"question","right","reason"}]`. A choice question takes the option as `choice`, and an open one the user's words as `text`, which a model marks, so the call may take up to `[harness] answer_timeout`, 60 seconds. `question` and `choice` count from 1. The service sends the harness the user's daily limit, from their [preferences](#preferences), as the query `dailyLimit`, and at it answers with an open one among them are refused, none recorded. The topic's level changes once the quiz's last question is answered.

Errors are those of [chat history](#chat-history), with these besides:

| Status | `code`                 | When                                              |
| ------ | ---------------------- | ------------------------------------------------- |
| 404    | `not_found`            | An unknown quiz or another user's                 |
| 409    | `already_answered`     | The user already answered one of the questions    |
| 402    | `daily_limit_reached`  | An open answer at the user's daily limit          |
| 502    | `topics_not_loaded`    | The exchange or the harness failed on the topics  |
| 502    | `quizzes_not_loaded`   | The exchange or the harness failed on the quizzes |
| 502    | `answers_not_recorded` | The exchange or the harness failed on the answers |
| 503    | `answers_not_recorded` | The user's daily limit couldn't be read           |

## Approvals

The harness keeps each action Zumi asked the user about. The app answers one through the channel service. The service checks, exchanges and sends the approvals request on as for chat history, and keeps no copy. The tools the user always allows are in their [preferences](#preferences).

| Route                                         | Query or body                 | Harness route            |
| --------------------------------------------- | ----------------------------- | ------------------------ |
| `GET /api/approvals`                          | `threadId`, `before`, `limit` | `GET /approvals`         |
| `GET /api/approvals/always-allowed`           | none                          | none, from `preferences` |
| `DELETE /api/approvals/always-allowed/{tool}` | none                          | none, from `preferences` |

- **Approvals.** The actions that belong to one page of a chat's messages, oldest first. `before` and `limit` name the page as for the [messages](#chat-history), so each page of messages brings its own, and one that waits is on the newest: `[{"id","runId","threadId","status","card"}]`. `card` is the A2UI message that shows the action, passed on as the harness made it, and null when the app can't draw it. The app's `A2UI-Renderer-Capabilities` header, which says what it can draw, goes to the harness too (see its [approvals](../../../harness/docs/architecture/overview.md#approvals)). `status` is `waiting` while it needs the user, `allowed`, `denied`, `replaced` or `expired` once settled, and `auto` or `always` for one that ran without asking: `always` since the user always allows its tool, `auto` by the checker or the user's mode.
- **Always allowed.** The names of the tools that no longer ask, such as `gmail_send_message`, from the user's `always_allowed_tools`. `DELETE` makes one ask again and answers those left. A name with anything but letters, digits, `_` and `-` is 404 before Postgres is asked. The app's `always_allow` answer goes to the harness through the channel service, which then adds the tool with [`PUT /api/users/{userId}/always-allowed/{tool}`](#preferences).

Errors are those of [chat history](#chat-history), with 502 `approvals_not_loaded` when the approvals can't be loaded, and 503 `approvals_not_loaded` when the always-allowed tools can't be read and 503 `always_allowed_not_changed` when one can't be turned off, while Postgres can't be reached.

## Usage

`GET /api/usage` answers what the user's runs used and cost in the last 30 UTC days, today included, for the app's Usage page. It takes no query. The harness adds it up on each request (its `GET /usage`); the service checks, exchanges and sends the request on as for chat history, and keeps no copy: `{"days","models","tools","topRuns","defaultDailyLimit","currency"}`, where the service adds `defaultDailyLimit` itself.

- **Days.** `[{"day","runs","cost"}]`, one for every day, oldest first, `day` such as `2026-12-26`.
- **Models.** `[{"agent","model","tokens","cost"}]`, most expensive first. `tokens` is input and output together, and `model` is null when the harness doesn't know it.
- **Tools.** `[{"tool","provider","calls","failures","cost"}]`, most expensive first. `provider` is null for a tool that reports none, and `cost` is null for one without a price.
- **Top runs.** `[{"runId","threadId","kind","question","finishedAt","tokens","cost"}]`, the 5 most expensive runs that still exist. `question` is the user's text, null for a run without one.
- **Default limit.** `defaultDailyLimit` is `[preferences] default_daily_limit`, the limit of a user who set none, the one default: a daily limit the user set is in the [preferences](#preferences), and every run, quiz answer and experiment run the service sends the harness carries the user's limit, or this default when they set none.
- **Currency.** `currency`, such as `USD`, is the one of every amount here and of the limits.

Errors are those of [chat history](#chat-history), with 502 `usage_not_loaded` when the usage can't be loaded.

## Experiments

The harness runs the experiments and changes the wiki's notes. The service checks, exchanges and sends each request on as for chat history, and keeps no copy. The code is in the user's wiki, so the `wiki` module reads and saves it on Gitea without the harness.

| Route                                      | Query or body                 | Goes to                                   |
| ------------------------------------------ | ----------------------------- | ----------------------------------------- |
| `GET /api/experiments`                     | `threadId`, `before`, `limit` | `GET /experiments`                        |
| `GET /api/experiments/{name}`              | none                          | `GET /experiments/{name}`                 |
| `POST /api/experiments/{name}/runs`        | none                          | `POST /experiments/{name}/runs`           |
| `GET /api/experiments/{name}/files`        | none                          | Gitea: the tree, then the files' contents |
| `PUT /api/experiments/{name}/files/{path}` | `{"content","sha"}`           | Gitea: `PUT contents/{path}`              |
| `POST /api/experiments/{name}/note`        | `{"run","note"}`              | `POST /experiments/{name}/note`           |
| `DELETE /api/experiments/{name}/note`      | `run`, `note`                 | `DELETE /experiments/{name}/note`         |

- **Experiments.** Each time the research agent ran an experiment in the runs that belong to one page of a chat's messages, which `before` and `limit` name as for the [messages](#chat-history), oldest first: `[{"runId","name","claim","prediction":{"metric","operator","threshold"},"run","verdict","result","durationMs","codePath"}]`. `runId` is the run whose reply it belongs under. `verdict` is `supported`, `refuted` or `failed`, and null with `run` and `durationMs` while the experiment goes on. `result` maps each metric to its value as text. `codePath` is the code's folder in the wiki, null until the run ends, since its save puts the code there. Which notes show a result is in [the notes' list](#notes).
- **One experiment.** `{"runs":[{"run","claim","verdict","result","startedBy","startedAt","durationMs","exitCode","changedFiles"}],"scriptPath","output","edited","editedFiles"}`, with the runs newest first. `startedBy` is `agent` or `user`. `changedFiles` are the files that differ from the run before's, compared by the harness from the code each run kept. `scriptPath` and `output` are the latest run's. `edited` is true while the code differs from what ran last because the user changed it, and `editedFiles` are the files the user changed last. The harness clones the wiki for it, so it may take up to `[harness] answer_timeout`.
- **Code.** `[{"path","sha","content"}]`, with paths from the experiment's folder. `content` is null for a file that isn't UTF-8 text or is too big for Gitea to send. Hidden files are left out.
- **Saving a file.** Commits `content` to a file that exists and answers `{"sha"}`, its new one. `sha` is the one the app read: when the file has another by now, Gitea refuses the commit and the app gets 409 `file_changed`. The service asks Gitea to act as the user's own account, with the `Sudo` header, so the commit's author is `<user id>@zumi.invalid`. The harness counts any author but the research agent as the user, so the save marks the experiment edited, and the agent can't declare over it. The repo is the caller's own and an empty or hidden part, `..` included, is 404, so no save leaves the experiment's folder or reaches another user.
- **Running again.** Streams the harness's `text/event-stream` untouched: `started`, `output` with what the code prints, then `finished` with the result or `failed` with a `code`: `not_run`, `result_edited` (it ran, but the user had changed the result in a note, so that note keeps the old one) or `wiki_unavailable`. The `message` beside it is the harness's own and not for the user. When the app leaves, the service drops the harness's response, which stops the run. The service sends the harness the user's daily limit as the query `dailyLimit`, as for quiz answers, and at it the run is refused with 402 `daily_limit_reached`; when the limit can't be read it is 503 `experiment_not_run`. A run may last up to `[harness] run_timeout`, 10 minutes. When too many experiments run, the harness's 429 and its `Retry-After` pass through.
- **Add to note.** Puts the result `run` in the note at `note`, a path from the wiki's root, in place of the experiment's earlier result there. Other notes stay as they are. Sending it again changes nothing.
- **Undo.** Takes the result `run` out of the note at `note` and keeps everything else there. When the note showed an earlier result of the experiment before, that one comes back. When the note doesn't show `run`, nothing changes.
- **Both changes** answer the experiment, as `GET /api/experiments/{name}` does, and may take up to `[harness] answer_timeout`, since the harness clones and pushes the user's wiki. A name with anything but small letters, digits and `-` is 404 before the harness is called, because it goes in the harness's path.

Errors are those of [chat history](#chat-history), with these besides:

| Status | `code`                   | When                                                                                             |
| ------ | ------------------------ | ------------------------------------------------------------------------------------------------ |
| 402    | `daily_limit_reached`    | A run at the user's daily limit                                                                  |
| 404    | `not_found`              | An unknown experiment, result or note, or another user's                                         |
| 404    | `not_found`              | A save to a file that doesn't exist or outside the experiment's folder                           |
| 409    | `result_edited`          | The user changed the result in the note, so nothing was changed                                  |
| 409    | `file_changed`           | The file changed since the app read it, so nothing was saved                                     |
| 429    | `too_many_runs`          | The user or the harness runs as many experiments as it may; `Retry-After` says when to try again |
| 502    | `experiments_not_loaded` | The exchange or the harness failed on the experiments                                            |
| 502    | `experiment_not_run`     | The exchange or the harness failed before the run started                                        |
| 502    | `note_not_changed`       | The exchange, the harness or the wiki failed on the change                                       |
| 502    | `wiki_unavailable`       | Gitea failed on the code                                                                         |

```mermaid
sequenceDiagram
  participant A as Tauri app
  participant P as Zumi API
  participant G as Gitea
  participant H as Harness
  A->>P: GET /api/experiments/hits/files
  P->>G: the tree, then the contents
  P-->>A: score.py with its sha
  A->>P: PUT /api/experiments/hits/files/score.py {content, sha}
  P->>G: PUT contents, Sudo: the user
  alt the file has another sha by now
    G-->>P: 422
    P-->>A: 409 file_changed
  else
    G-->>P: committed as the user
    P-->>A: the new sha
  end
  A->>P: POST /api/experiments/hits/runs
  P->>H: POST /experiments/hits/runs
  H-->>A: started, output, finished, through the Zumi API
  Note over A,H: when the app leaves, the run stops
```

## Sign-in and run tokens

The `auth` module is the token vault: it keeps each user's Keycloak offline token and hands out short tokens that Keycloak issues from it, so no service passes the user's 5-minute token along. It runs as the realm's `zumi-app` client (`[sign_in] client_id`), whose secret only this service holds.

| Route                      | Caller and credential                                                 | Does                                                                                                              |
| -------------------------- | --------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `POST /api/auth/session`   | The app, `{code, codeVerifier, redirectUri}`                          | Redeems the code, keeps the offline token, opens an app session, answers `{sessionToken, accessToken, expiresIn}` |
| `POST /api/auth/token`     | The app, `Authorization: Bearer <session token>`                      | Answers a fresh app token, `{accessToken, expiresIn}`                                                             |
| `POST /api/auth/logout`    | The app, `Authorization: Bearer <session token>`                      | Ends that app session, 204; the offline token stays for runs                                                      |
| `PUT /api/runs/{runId}`    | The harness, with the user's token for `zumi-api`                     | Records the run with the scopes in `[runs] scopes`, 204, also when the user already has it                        |
| `POST /api/run-tokens`     | The harness, with its own client-credentials token, `{runId, userId}` | Answers a run token, `{accessToken, expiresIn, scope}`                                                            |
| `DELETE /api/runs/{runId}` | The harness, with its own client-credentials token                    | Ends the run, 204, also when it already ended                                                                     |

- **Sign-in.** The app opens Keycloak's login page in the system browser for `zumi-app` with PKCE (S256), asking `openid offline_access app search browse schedule connections tasks`, and sends the code it gets back with its verifier. The service redeems it with the client secret, then refreshes the offline token with `scope=openid app` (`[sign_in] app_scope`), so the app's token is for `zumi-channel` and `zumi-api` and never carries `zumi-mcp`. It refuses a sign-in whose granted scope lacks `offline_access` or a scope in `[runs] scopes` with 401 `invalid_grant`, and checks the app token with `keycloak-auth` to learn the user. A sign-in it refuses after Keycloak issued the offline token, for any reason after the code is redeemed, such as a missing scope, a refused `openid app` refresh or a database failure, revokes that token at Keycloak's revocation endpoint; a failed revocation is logged.
- **Offline tokens.** One per user in `offline_tokens`, encrypted with AES-256-GCM under `[sign_in] offline_token_encryption_key` (32 bytes in base64, a secret), with a random 12-byte nonce per row and the user's id as associated data, so a row can't be moved to another user. A new sign-in replaces the row and revokes the old token at Keycloak's revocation endpoint; a failed revocation is logged and the sign-in goes on. An offline token that can't be decrypted, such as after the key changes, counts as none: the app is asked to sign in again and run tokens are refused. Each offline token's own `exp` is 30 days after Keycloak issued it, and every refresh hands back a new one with the full grant, so after each refresh the service stores the new one, only if the row still holds the token it refreshed with, so a sign-in in between wins. A failure to store it is logged and the refreshed token is still returned.
- **App sessions.** The session token is 32 random bytes in base64url, kept by the app in the OS keychain. `sessions` holds only its SHA-256 hash, one row per sign-in, and refuses it once it has gone unused for `[sign_in] session_idle` (30 days). Each refresh sets `last_used_at` and pushes `expires_at` to `session_idle` after it, so an app in use never signs in again and one left unused that long does. `/ws` and `/api` keep checking Keycloak app tokens, never session tokens.
- **Runs.** The harness records a run when it starts one with the caller's token, exchanged for `zumi-api`. Every run gets the scopes in `[runs] scopes`, `search browse schedule connections tasks`. The harness decides which tools it offers. The run id is the harness's run id, a UUID.
- **Run tokens.** The harness asks with its own client-credentials token, checked as a service account whose `client_id` is `[runs] client_id` (`zumi-harness`), and names the run and the user it runs for, as the harness recorded the run. A run that isn't that user's is refused like an unknown run, so a harness run whose id another user registered here never gets that user's token. The service refreshes the run's user's offline token with `scope=openid <run scopes>`, so Keycloak issues the token: the user as `sub`, audience `zumi-mcp`, and `zumi-harness` from the `tasks` scope so Zumi can call the harness's own task endpoints with it, only the run's scopes, 5 minutes. Each request is also the revocation check: a disabled user, or one whose access to `zumi-app` was removed, gets `agent_access_ended`. A run that ended, or started more than `[runs] max_age` (24 hours) ago, gets no more tokens.

Errors are JSON `{"code","message"}` with a fixed message. A missing or invalid caller token gets the `keycloak-auth` extractor's 401, as for chat history.

| Status | `code`                 | When                                                                                                                       |
| ------ | ---------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| 401    | `invalid_grant`        | Keycloak refused the sign-in code, its verifier or redirect URI, or the sign-in lacks a scope or its app token was refused |
| 401    | `unauthorized`         | No, unknown, expired or ended session token, or Keycloak refuses the offline token; sign in again                          |
| 403    | `forbidden`            | A run-token or end-run caller that isn't the harness's service account                                                     |
| 403    | `agent_access_ended`   | The run's user has no usable offline token, or Keycloak refuses it (disabled user, revoked access)                         |
| 404    | `not_found`            | A `/api/runs/{runId}` id that isn't a UUID, an unknown run or another user's run                                           |
| 409    | `sign_in_needed`       | A run for a user who has no offline token                                                                                  |
| 409    | `run_ended`            | A run token for a run that ended or is older than `[runs] max_age`                                                         |
| 422    | `invalid_request`      | A body the service can't parse, such as a `runId` that isn't a UUID in `POST /api/run-tokens`                              |
| 502    | `keycloak_unavailable` | Keycloak can't be reached or refuses for another reason                                                                    |
| 503    | `unavailable`          | Postgres can't be reached                                                                                                  |

```mermaid
sequenceDiagram
  participant A as Tauri app
  participant K as Keycloak
  participant P as Zumi API auth
  participant H as Harness (zumi-harness)
  participant B as Zumi API MCP server
  A->>K: system browser: zumi-app, PKCE, scope openid offline_access app search browse schedule connections tasks
  K-->>A: code
  A->>P: POST /api/auth/session {code, codeVerifier, redirectUri}
  P->>K: redeem the code with the zumi-app secret
  K-->>P: offline token
  P->>K: refresh with scope=openid app
  K-->>P: app token aud=[zumi-channel, zumi-api]
  P->>P: store the offline token encrypted, revoke the one it replaces, store the session hash
  P-->>A: sessionToken, accessToken, expiresIn
  A->>P: later, POST /api/auth/token, Bearer session token
  P->>K: refresh with scope=openid app
  P-->>A: accessToken, expiresIn
  H->>P: PUT /api/runs/{runId}, Bearer user token for zumi-api
  P-->>H: 204
  H->>K: client credentials as zumi-harness
  H->>P: POST /api/run-tokens {runId, userId}, Bearer harness token
  P->>K: refresh the user's offline token with scope=openid search browse schedule connections tasks
  alt the user can still act
    K-->>P: run token aud=zumi-mcp zumi-harness, scope search browse schedule connections tasks, sub=user, 5 minutes
    P-->>H: accessToken, expiresIn, scope
    H->>B: tools/call web_search, Bearer run token, Run-Id
    B->>B: check the token (aud zumi-mcp), the run is the user's and open, search is in scope
    B-->>H: CallToolResult
  else disabled user or revoked access
    K-->>P: invalid_grant
    P-->>H: 403 agent_access_ended
  end
  H->>P: DELETE /api/runs/{runId} when the run ends
```

## Wiki tokens

Each user's wiki is one private repo on Gitea, named after their Keycloak id and owned by the Gitea admin the service signs in as (`[gitea] username`, `zumi-admin`). The research agent reads and writes it over git with a token of the run's own:

| Route                   | Caller and credential                                                 | Does                                                                            |
| ----------------------- | --------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| `POST /api/wiki-tokens` | The harness, with its own client-credentials token, `{runId, userId}` | Makes the user's wiki on first use, answers `{repoUrl, accessToken, expiresIn}` |

- **Check.** The caller and the run are checked as for a run token: only the harness, and only for a run that is that user's, has not ended and started less than `[runs] max_age` ago.
- **One account per user.** Gitea can't limit a token to one repo, so the limit is the account the token belongs to. On first use the service makes a Gitea account and then a private repo, both named after the user's id, so a first use that was cut short is finished by the next one, and gives the account write access to that repo and nothing else. The account is restricted, so it sees no other repo, and nobody has its password. As the account doesn't own the repo, its tokens can't delete it, make it public or change its settings. `GITEA__repository__MAX_CREATION_LIMIT=0` and `GITEA__repository__ALLOW_FORK_WITHOUT_MAXIMUM_LIMIT=false` on Gitea keep it from making or forking repos of its own; any Gitea the service uses needs both.
- **Expiry.** Gitea's tokens don't expire, so the service deletes them. A token lasts `[gitea] token_ttl` (1 day), which `expiresIn` says, and the harness asks for a new one 30 seconds before that (`[mcp] renew_before_s`), so no run uses a token this old. `zumi-api delete-old-wiki-tokens`, which a clock outside the service starts once a day (see [jobs](../development/getting-started.md#jobs)), asks Gitea for every account and each one's tokens and deletes those that are older. It touches only accounts named after a user's id and tokens named with an id, as the service names both, so never the admin's. A token Gitea can't delete is logged, the others still go, and the command exits with 1; the next one tries it again. So a token works for up to two days, also after its run ended.
- **Address.** `repoUrl` is under `[gitea] url`, so the harness must reach Gitea at the same address as the service. Git LFS uses the address of the request, not Gitea's `ROOT_URL`.

| Status | `code`             | When                                                                              |
| ------ | ------------------ | --------------------------------------------------------------------------------- |
| 403    | `forbidden`        | The caller isn't the harness's service account                                    |
| 404    | `not_found`        | An unknown run or another user's                                                  |
| 409    | `run_ended`        | The run ended or is older than `[runs] max_age`                                   |
| 422    | `invalid_request`  | A body the service can't parse                                                    |
| 502    | `wiki_unavailable` | Gitea can't be reached or refuses, such as for a wrong `ZUMI_API_GITEA__PASSWORD` |

```mermaid
sequenceDiagram
  participant H as Harness (zumi-harness)
  participant P as Zumi API wiki
  participant G as Gitea
  participant C as delete-old-wiki-tokens
  H->>P: POST /api/wiki-tokens {runId, userId}, Bearer harness token
  P->>P: the caller is the harness, the run is the user's and open
  P->>G: does the user's account reach their repo?
  opt first use
    P->>G: make the private repo and the restricted account, give it write access
  end
  P->>G: make the token, scope write:repository
  P-->>H: repoUrl, accessToken, expiresIn
  H->>G: clone and push with the token
  loop every day
    C->>G: the wiki accounts and each one's tokens
    C->>G: delete each token older than a day
  end
```

## Notes

The app reads the user's wiki through the service, which reads Gitea as the admin on every call and keeps no copy. The repo is always the one named after the id in the caller's token, so no request can name another user's.

| Route                        | Answers                                                         |
| ---------------------------- | --------------------------------------------------------------- |
| `GET /api/wiki/notes`        | Every note, newest first, without its text                      |
| `GET /api/wiki/notes/{path}` | One note: its markdown, citations, sources and visuals          |
| `GET /api/wiki/files/{path}` | A file's bytes, such as a visual's, with Gitea's `Content-Type` |

- **Paths.** `{path}` is a path from the wiki's root, such as `k8s/pods.md`, percent-encoded. It must be exactly the path of a regular file on `main` outside hidden folders, so `..`, a symlink or a hidden file is 404. A note is a markdown file outside `sources/`, `media/` and `experiments/`.
- **The list.** `[{"path","subject","title","updatedAt","sourceCount","experiments":[{"name","run"}]}]`. `subject` is the note's top folder, null at the root; grouping by it gives the subject tree, and the first notes are the recent ones. `title` is the note's first `# ` heading, or its file name. `updatedAt` is the file's last commit, and `sourceCount` counts the sources it cites. `experiments` are the results the user added to the note, read from the marker lines around each, so they are right after a rename or an edit in Obsidian too. A user with no wiki yet gets `[]`.
- **A note.** The same fields, and:
  - `content`: the markdown as saved.
  - `citations`: `[{"marker","sourceId","quote","machineRead"}]`, one per marker such as `[src_13e0c4b317d6:2-3]`. `quote` is the cited lines of the snapshot in the wiki's `sources/`, null when the wiki lacks them. `machineRead` says that a model read one of those lines from a picture.
  - `sources`: what the harness's ledger says of the cited sources in the order they are first cited, then of the images shown (see [the harness's `GET /sources`](../../../harness/docs/architecture/overview.md#the-ledger)). `fileId` opens the saved file at `GET /api/sources/{fileId}`, and is null when none was kept. A source the user's runs never read is left out.
  - `visuals`: `[{"target","path","sourceId"}]`, one per `![[target]]` embed whose file is in the wiki. `path` opens it at `GET /api/wiki/files/{path}`, and `sourceId` names an online image's entry in `sources`.

| Status | `code`                    | When                                                   |
| ------ | ------------------------- | ------------------------------------------------------ |
| 404    | `not_found`               | No such note or file in the user's wiki                |
| 502    | `note_sources_not_loaded` | The exchange or the harness failed on a note's sources |
| 502    | `wiki_unavailable`        | Gitea can't be reached or refuses                      |

```mermaid
sequenceDiagram
  participant A as App
  participant P as Zumi API wiki
  participant G as Gitea
  participant K as Keycloak
  participant H as Harness
  A->>P: GET /api/wiki/notes/k8s/pods.md, app token
  P->>G: the files in the caller's repo
  P->>G: the note, then the snapshots it cites
  P->>K: exchange the app token for the harness
  P->>H: GET /sources?id=src_...&id=img_...
  H-->>P: the user's own reads of them
  P-->>A: markdown, citations with quotes, sources, visuals
```

## Source files

The raw file of each source a run reads, such as the PDF behind a citation, is kept in a private S3 bucket (`[sources]`), R2 when deployed. Nobody but this service has its keys.

| Route                       | Caller and credential                                                                   | Does                                                       |
| --------------------------- | --------------------------------------------------------------------------------------- | ---------------------------------------------------------- |
| `PUT /api/sources/{sha256}` | The harness, with its own client-credentials token, `Run-Id`, `User-Id`, `Content-Type` | Keeps the body, answers `{"url": "/api/sources/{sha256}"}` |
| `GET /api/sources/{sha256}` | The app, with its app token                                                             | 307 to a fresh signed link to the file                     |

- **Private to one user.** The object's key is `<user id>/<sha256>`, so every file belongs to one user, whether they gave it or a run found it on the web, and the `Source-Origin` header the harness sends changes nothing. `GET` looks only under the caller's own id: another user's file is 404 like one that doesn't exist, until a run of the caller's own keeps the same bytes.
- **Keeping.** The caller and run are checked as for a wiki token, and the body must hash to the path's SHA-256 and be at most `[sources] max_bytes` (50 MB, the harness's own limit).
- **Opening.** The link is signed for `[sources] link_ttl` (5 minutes) and works without a token, so the app must not store it. It should read `Location` rather than follow the redirect with its `Authorization` header, which S3 refuses beside a signed URL.

| Status | `code`                | When                                                                                     |
| ------ | --------------------- | ---------------------------------------------------------------------------------------- |
| 403    | `forbidden`           | A `PUT` whose caller isn't the harness's service account                                 |
| 404    | `not_found`           | A `PUT` for an unknown run or another user's; a `GET` for a file the caller doesn't have |
| 409    | `run_ended`           | A `PUT` for a run that ended                                                             |
| 422    | `invalid_request`     | A missing or malformed header, a body over the limit or one that doesn't match its hash  |
| 502    | `sources_unavailable` | The bucket can't be reached or refuses, such as while its keys are empty                 |

## Uploads

A file or picture the user attaches in the chat goes to the same bucket. The research agent reads files from there, and Zumi and the research agent look at pictures (see [the harness's uploads](../../../harness/docs/architecture/overview.md#uploads)).

| Route                               | Caller and credential                       | Does                                                                                             |
| ----------------------------------- | ------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| `POST /api/uploads`                 | The app, with its app token, `Content-Type` | Keeps the body, answers `{"sha256": "<its SHA-256>", "mediaType": "<its kind>"}`                 |
| `GET /api/uploads/{sha256}/content` | The app, with its app token                 | 200 with the file's bytes and its kind in `Content-Type`; `HEAD` tells whether it is still there |
| `DELETE /api/uploads/{sha256}`      | The app, with its app token                 | Deletes the file, answers `{"sha256": "<its SHA-256>"}`                                          |
| `GET /api/uploads/{sha256}`         | The harness, with a run token and `Run-Id`  | 200 with the file's bytes and its kind in `Content-Type`                                         |

- **Kinds.** The bytes decide, not the file's name or the app's `Content-Type`: a file that starts with `%PDF-` is `application/pdf`, a ZIP archive that holds `word/document.xml` is a Word document (`application/vnd.openxmlformats-officedocument.wordprocessingml.document`), one with the first bytes of a PNG, JPEG, GIF or WebP is that picture, and one that is UTF-8 text without a zero byte is `text/plain`, or `text/html` when the app says so. Anything else, such as a spreadsheet, an old `.doc` or an empty file, is refused, because the harness can't read it.
- **Size.** At most `[uploads] max_bytes` (20 MB), the harness's own `[sources] upload_max_bytes`, and for a picture `[uploads] max_picture_bytes` (3 MB), the harness's own `[pictures] max_bytes`. The app makes a bigger picture smaller before it uploads it. An upload also has to finish within `[app] request_timeout` (2 minutes), so 20 MB needs about 1.5 Mbit/s.
- **Private to one user.** The object's key is `uploads/<user id>/<sha256>`, apart from the source files, so a file a run kept never counts as an upload. A run gets only the files of its own user, after the same check of its token and run as a MCP call.
- **Kept until the user deletes it.** Uploading the same file again replaces it with itself. A run never keeps a second copy of an upload as a source, so deleting it leaves none, and a source with the same bytes that a run read from a link stays. What a run already read stays as text in the user's wiki. Deleting a file that is already gone answers 200 too.

| Status | `code`                | When                                                                     |
| ------ | --------------------- | ------------------------------------------------------------------------ |
| 403    | `forbidden`           | A `GET` without a run of the token's user                                |
| 403    | `run_ended`           | A `GET` for a run that ended                                             |
| 404    | `not_found`           | A `GET` for a file the user didn't upload or deleted                     |
| 413    | `file_too_large`      | A `POST` over the limit                                                  |
| 415    | `unsupported_file`    | A `POST` of a kind the harness can't read                                |
| 422    | `invalid_request`     | A `POST` whose body broke off                                            |
| 502    | `uploads_unavailable` | The bucket can't be reached or refuses, such as while its keys are empty |

## Tokens

`keycloak-auth` checks every app token locally: the RS256 signature against the realm's keys, the issuer `<public_url>/realms/<realm>`, that `aud` names `zumi-api` (`[auth] client_id`), `exp` and `nbf`, that `typ` is `Bearer` and that `sub` is a UUID, the user's Keycloak id. The app token, which the app gets from `/api/auth/session` and `/api/auth/token`, carries both `zumi-channel` and `zumi-api` as audiences, so one token works for both services. The MCP server checks run tokens the same way, but for the audience `zumi-mcp` (`[mcp] audience`), with a second checker that shares the realm's cached keys.

For each request, the service exchanges the app token with `Keycloak::exchange` as `zumi-api`, for `audience=zumi-harness` (`[harness] audience`). The harness sees the user as `sub` and `zumi-api` as `azp`, and refuses another user's thread with 404, which the service passes on. The app's token stays valid until it expires, even after the user signs out, but Keycloak then refuses to exchange it. `Keycloak::exchange` returns that refusal as `ExchangeError::InvalidToken`. A signed-out user gets 401 with `WWW-Authenticate: Bearer error="invalid_token"`, and any other refusal stays 502. Nothing billing-related goes in the token; billing will live in the service's own tables.

```mermaid
sequenceDiagram
  participant A as Tauri app
  participant P as Zumi API (zumi-api)
  participant K as Keycloak
  participant Z as Zumi harness
  A->>P: POST /api/threads {kind: general}, Bearer app token
  P->>P: check the token (aud zumi-api)
  P->>K: exchange it (audience=zumi-harness)
  K-->>P: token aud=zumi-harness, azp=zumi-api, sub=user
  P->>Z: POST /threads {kind: general}
  Z-->>P: 200 the user's thread, made on first use
  P-->>A: 200 thread
  A->>P: GET /api/threads/{id}/messages?before&limit, Bearer app token
  P->>P: check the token (aud zumi-api)
  P->>K: exchange it (audience=zumi-harness)
  K-->>P: token aud=zumi-harness, azp=zumi-api, sub=user
  P->>Z: GET /threads/{id}/messages?before&limit
  alt the user's thread
    Z-->>P: 200 messages
    P-->>A: 200 messages
  else another user's thread
    Z-->>P: 404
    P-->>A: 404 not_found
  end
```

## MCP server

The MCP server serves MCP over streamable HTTP at `POST /api/mcp`, with `rmcp`. It runs stateless: it keeps no MCP session, answers each request on its own, as JSON, and needs no `initialize` before a call. Clients such as the harness open a session for each call anyway.

- **Tokens.** Every request needs a run token from `/api/run-tokens`: a Keycloak token for the audience `zumi-mcp`, issued to a user, who is the caller. The app's token, for `zumi-api`, is refused. A request without a valid run token gets the `keycloak-auth` extractor's 401, the same as `/api`'s first 401 row, before MCP sees it; the harness then gets a fresh run token and retries once.
- **Runs.** Every request also needs a `Run-Id` header naming a run in `run_grants` that belongs to the token's user, has not ended and started less than `[runs] max_age` ago. Otherwise the MCP server answers 403 before MCP sees it: `{"code":"forbidden"}` for a missing, malformed, unknown or another user's run, `{"code":"run_ended"}` for an ended or too-old one. While Postgres can't be reached the MCP server can't check the run, and answers 503 `{"code":"unavailable"}`.
- **Scopes.** Each MCP tool needs a scope in the run token's `scope` claim: `web_search` needs `search`, the four schedule tools need `schedule`, and the tools of the user's connected items and of their [memory](#memory) need `connections`. `tools/list` holds only the tools the run's token may call. A call without the scope is the JSON-RPC error `-32600` "This run may not use the tool." A tool with no scope listed can't be called at all.
- **Hosts.** The MCP server answers only the `Host` values in `[mcp] allowed_hosts`, as `rmcp` checks against DNS rebinding, and 403 to any other. In Docker Compose that list adds `zumi-api`, the name the harness reaches it by.
- **Read or write.** Each tool says whether it only reads with MCP's `readOnlyHint` annotation. The harness offers only the tools marked read-only, and Zumi the others too, each of which it asks the user about first when it matters (see the harness's [approvals](../../../harness/docs/architecture/overview.md#approvals)).
- **Names.** The MCP server's own tools, such as `web_search`, have no prefix. The tools of a user's connected items are named by the item's catalog id, such as `gmail_search_threads` and `google_calendar_list_events`. The service doesn't start with a catalog in which two of those names, or one of them and one of the MCP server's own, are the same. An id can't be read back from a name exactly, so each connected item's tool also has the id in its `_meta` under `com.zumi/marketplace-item`, by which the harness leaves out the tools of an item the user switched off. The MCP server's own tools have none. The memory tools are named `hindsight_` and Hindsight's name, such as `hindsight_recall`, and have none either.
- **Errors.** A call the MCP server can't take is a JSON-RPC error with a fixed message: `-32602` for an argument out of range, such as `count must be from 1 to 10`, and `-32603` with "The MCP server could not run the tool. Try again." when the call carries no verified user or the result can't be encoded. The cause goes only to the logs. A tool that ran and failed, such as a search every provider failed, answers a result with `isError: true` instead.
- **Provider.** A tool that asks an outside service returns `structuredContent` with `provider`, the service that answered, which the harness records in its tool usage. `web_search` also lists every service it asked in `tried` (see [Web search](#web-search)).

### Connected items

A run with the `connections` scope also gets the tools of the MCP servers its user connected (see [Connected accounts](#connected-accounts)). Every run has the scope. The MCP server offers the tools the catalog lists for the item and the user approved, and no other tool of the server. It marks those under `tools` read-only, and one of them that its server marks as not read-only is neither offered nor called. Those under `writes` change something, and it marks them so. An entry's `arguments` names all the arguments the MCP server offers and takes for the tool, and it refuses a call with any other. Each of them must show on the user's approval card for what it does. So Gmail's `htmlBody`, which could hide something the card doesn't show, and Calendar's old `attendeeEmails`, which would invite people without the card's guest list, are left out, and so is whatever a server adds later. An entry may also give a `tool`, the server's name for it when the MCP server offers it under another, and a `description` for the model: `send_draft` is the server's `send_message` with only its `draftId`, with which the server ignores every other argument. Other descriptions and the input schemas come from the server; they are the same for every user, so the MCP server keeps them in memory for `[connections] tools_max_age` (1 hour) and asks a server again only at the first `tools/list` or call after that or after a restart. The harness lists the MCP server's tools when a run starts and again on each successful tool call, so a listing must be quick. When a server fails or takes longer than `[connections] timeout` (10s), the MCP server offers the tools it kept, if any, leaves out only that server's otherwise, and doesn't ask it again for that user for `[connections] tools_retry_after` (1 minute). So after a restart, an item whose server is down or that needs a reconnect offers no tools, and Zumi says it can't use the account right now.

For a call the MCP server is an MCP client of the item's server, with `rmcp`, and sends the user's access token for it, never the run token. It opens with `server/discover` at MCP version 2026-07-28, and with `initialize` at 2025-11-25 at a server that doesn't know it. It says that it can show a form, since Google refuses to send an email without that. When the server refuses the token with 401, the MCP server refreshes it once and tries again. A server that refuses the request answers the model "Gmail refused the request.", and one that fails or is too slow "Gmail didn't answer. Try again later." Neither the refusal's body nor a server's error text is logged: the log filter leaves out `rmcp`'s transport worker, which would log it. An entry's `markdown` names the argument that holds an email's text. The model writes it in Markdown, the card shows it formatted, and the MCP server sends it as `htmlBody`, made by `src/mcp/connected/domain.rs` with `comrak`. HTML in the text is sent as plain characters, an image as a link, only `http`, `https` and `mailto` links keep their address, and a link's title and a code block's language are left out, so the email holds nothing the card doesn't show.

The answer goes back as text, cut at `[connections] max_result_chars` (50,000) characters, with the provider's id as `structuredContent.provider` and, for a read, the server's whole structured answer as `structuredContent.data`, which the harness uses for the approval card and keeps from the model. What a read returns is mail and files other people wrote, so it is never kept, and a repeated call asks again. An item that isn't connected or needs a reconnect answers an error that says so and names the Skills & MCP page.

**A server's own question.** Google asks the user itself before an email goes to someone else or an event invites people, and a company account may ask before a read too (Google's [guide](https://developers.google.com/workspace/guides/mcp-elicitation)). It answers the call with MCP's `InputRequiredResult`: `{"resultType":"input_required","inputRequests":{...},"requestState":"..."}`, where each input request is an `elicitation/create` form. The MCP server never answers it. It hands the result to the harness as it came, as its own answer to the call, and the harness asks the user and repeats the same call, with the same `Idempotency-Key`, adding MCP's `inputResponses`, an answer per input request such as `{"action":"accept","content":{...}}`, and the `requestState` unchanged. The MCP server sends both on with the call, and each further question the server asks goes back to the harness the same way. `rmcp` hands an `InputRequiredResult` only to a client at MCP 2026-07-28 or later; an older one gets the JSON-RPC error `-32600` instead.

**Writes run once.** The table `tool_idempotency_keys` holds a row for each write, keyed by the user and the `Idempotency-Key`. A call without that header is refused, and so is one whose key already has a row for another tool or other arguments: it is not sent, and the model is told to call the tool again.

| Column         | Holds                                                                                                                                                       |
| -------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `user_id`      | The caller's `sub`                                                                                                                                          |
| `tool_call_id` | The `Idempotency-Key` the call came with                                                                                                                    |
| `tool`         | The tool's name                                                                                                                                             |
| `arguments`    | The call's arguments, as JSON                                                                                                                               |
| `response`     | `{"asked": ...}`, the server's `InputRequiredResult`, or `{"finished": ...}`, what a write answered the model; empty while a call was sent and not answered |
| `created_at`   | When it was first called                                                                                                                                    |

The row is there before the write is sent. A repeated call gets the question or the result the row holds. A call that answers the question the row holds, with its `requestState`, empties the row's `response` and is sent once; one with another `requestState` or no answer gets the held question again. A new write is sent without any answer it carries, since no question of its own was asked yet. A read keeps no row, so its answer is sent on as it comes, and only a write's failure deletes a row. With an empty `response`, an earlier call was sent and its answer never came, so the MCP server doesn't send it again and says that the action may or may not have been done and that the user should check. It says the same of an answer that leaves this open: a timeout, a server error or one it can't read. A call the server refused with an HTTP 4xx, or that never reached it, deletes its row, so it can be tried again. The user's next write deletes their rows older than 7 days, which is as long as Google keeps a question open.

```mermaid
sequenceDiagram
  participant U as user, in the app
  participant H as Zumi harness
  participant P as Zumi API MCP server
  participant D as tool_idempotency_keys
  participant G as Google's MCP server
  U->>H: Allow once, on Zumi's card
  H->>P: tools/call gmail_send_message, Idempotency-Key
  P->>D: new row
  P->>G: tools/call send_message
  G-->>P: InputRequiredResult: inputRequests, requestState
  P->>D: response: asked
  P-->>H: the same InputRequiredResult
  H-->>U: Google's question and choices
  U->>H: a choice
  H->>P: the same call, inputResponses, requestState
  P->>D: the held requestState? response emptied
  P->>G: the same call, inputResponses, requestState
  G-->>P: sent, or declined
  P->>D: response: finished
  P-->>H: result
```

### Memory

Every run with the `connections` scope also gets the tools of its user's long-term memory, without the user connecting anything. The memory is [Hindsight](https://github.com/vectorize-io/hindsight), its own container in Docker Compose, which keeps its data in the `hindsight` schema of the same Postgres. Hindsight serves MCP for each memory bank at `/mcp/{bank_id}/`, and the MCP server uses the user's id as the bank id, so a call only ever reaches the caller's own bank.

- **Mission.** Before the first memory call of a user since the service started, the MCP server sends Hindsight `PUT /v1/default/banks/{user id}` with `{"retain_mission": ...}`, the text in `src/mcp/connected/retain_mission.md`, which makes the bank or updates it, so `retain` keeps only what the user says about themselves and quiz results. A failed `PUT` is logged and tried again before the next call; the call goes on, since Hindsight makes a missing bank on its first use, without the mission until a later `PUT` sets it.
- **Cost.** What Hindsight's own model costs when it keeps, recalls or reflects is not counted anywhere yet, so it is in neither the user's usage nor their daily limit. This is a known gap.

- **Key.** Hindsight runs with its API key tenant extension, so it refuses a request without `Authorization: Bearer` and the key in `HINDSIGHT_API_TENANT_API_KEY`. The MCP server sends `[hindsight] api_key`, a secret, which is `HINDSIGHT_API_KEY` in Docker Compose, the same for both. The key reaches every bank, so only this service holds it.
- **Tools.** Hindsight's `HINDSIGHT_API_MCP_ENABLED_TOOLS` in `docker-compose.yaml` registers only `recall`, `reflect` and `retain`, so those are all it lists, and the MCP server offers and sends on whatever it lists, so every deployment of Hindsight must set it too, as `hindsight_recall`, `hindsight_reflect` and `hindsight_retain`, with Hindsight's descriptions, input schemas and read-only hints: `recall` and `reflect` read, `retain` writes. It lists them as it lists a connected server's, kept for `[connections] tools_max_age` and not asked again for `[connections] tools_retry_after` after a failure, so while Hindsight is down a run has no memory tools.
- **Calls.** A call is sent on to the user's bank with the prefix taken off and Hindsight's answer handed back as it came. A call keeps no row in `tool_idempotency_keys`, so a repeated `retain` is sent again. `reflect` writes its answer with a model, so a call may take up to `[hindsight] timeout` (60 seconds); listing the tools takes at most `[connections] timeout`. Hindsight's own error is the tool's error text; one that doesn't answer is "Memory didn't answer. Try again later."

### Skills

The MCP server also serves the skills the run's user installed (see [Skills & MCP](#skills--mcp)), with MCP's Skills extension (SEP-2640), which `rmcp` supports. `skills/list` answers each one with its front matter and, for each of its files, the URI, such as `skill://daily-plan/SKILL.md`, the SHA-256 and the size. `skills/get` answers one of them. `resources/read` answers a file's text and `resources/list` each skill's `SKILL.md`. Another user's skill is unknown. The files come from the user's install, not from the catalog, and the MCP server leaves out an install whose files no longer have the digest stored with it, and logs it. No scope is needed, since a skill is only text the user chose for their own runs.

### Rerun dedupe

The harness sends each call's LangChain tool call id in the `Idempotency-Key` HTTP header, so a call it repeats with the same id, such as a step of a run it takes over after a crash, gets the result of the first. A run the harness takes over gets run tokens the same way, so its repeated calls reach the MCP server. The MCP server stores each call's result in `tool_idempotency_keys`, keyed by the user and that id:

| Column         | Holds                                                                                                                                                                                                |
| -------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `user_id`      | The caller's `sub`                                                                                                                                                                                   |
| `tool_call_id` | The `Idempotency-Key` the call came with                                                                                                                                                             |
| `tool`         | The tool's name                                                                                                                                                                                      |
| `arguments`    | The call's arguments, as JSON                                                                                                                                                                        |
| `response`     | `{"finished": …}` with the whole MCP `CallToolResult`, as JSON. A connected item's write keeps a row while it runs, with no `response`, or while it waits for the user's answer, with `{"asked": …}` |
| `created_at`   | When it was stored                                                                                                                                                                                   |

`call_tool` looks up the user and id first and returns the stored result without running the tool, when the stored call was to the same tool with the same arguments. A call with an id already stored for another tool or other arguments, as from a model that numbers its tool calls per turn, runs and is not stored. Otherwise it runs the tool and stores what it returned, unless the result is an error: a failed call did nothing worth keeping, and a rerun may succeed. Another user's call with the same id runs the tool for them. A call without the header, or with an empty one, always runs and is not stored. For the MCP server's own tools a row exists only once the result does.

A failing `tool_idempotency_keys` never fails a call of the MCP server's own tools. When the lookup fails, such as when the table is missing, the tool runs as if nothing were stored, and when the result can't be stored, it is logged and returned anyway. A Postgres that can't be reached at all stops the call earlier, at the run check. A rerun then searches again rather than failing. `[database] acquire_timeout` (2s) bounds each wait for a connection, so a down Postgres adds at most two waits to a call.

Search has no side effects, but its result is stored too, so a rerun gets the same sources. A rerun of a tool that writes must not write twice even when nothing was stored. `create_schedule` makes the job's id from the run id and the tool call id, so a rerun finds the job it made, and changing or deleting a job twice leaves it as once. A connected item's tool that writes, such as sending an email, runs once (see [Connected items](#connected-items)). A row is deleted once it is 7 days old, when the same user's next row is stored.

```mermaid
sequenceDiagram
  participant H as Harness (zumi-harness)
  participant P as Zumi API MCP server
  participant D as tool_idempotency_keys
  participant S as Search providers
  participant R as Reranker
  H->>P: tools/call web_search, Bearer run token, Run-Id, Idempotency-Key: call id
  P->>P: check the token (aud zumi-mcp), the user is sub, the run is theirs and open, search in scope
  P->>D: result for (user, call id)?
  alt stored
    D-->>P: result
  else not stored
    P->>S: the providers in [search] priority, until one answers
    S-->>P: results
    P->>R: POST /rerank: query, title and preview of each unique result
    R-->>P: a score for each, or a failure that keeps the provider's order
    P->>D: store (user, call id, web_search, result)
  end
  P-->>H: CallToolResult: text, structuredContent.provider and tried
```

### Web search

`web_search` takes `query` and an optional `count`, a whole number from 1 to `[search] max_results`, `[search] default_results` when left out. Its input schema states that range as the `minimum` and `maximum` of `count`. Any other whole number, such as 0, 256 or -1, is the JSON-RPC error `-32602` `count must be from 1 to 10`. A `count` that isn't a whole number, such as `"five"` or 2.5, fails before the tool runs, as rmcp's `isError` result `failed to deserialize parameters: ...`. It asks the providers in `[search] priority` one after another and takes the first that answers. Each provider is one file in `src/search/`, and `[search.providers]` in `config.toml` holds a table with its `url` and `api_key`. Adding one means a file, a name in the `Provider` enum, an arm in `Search::ask` and its table. Startup fails when `priority` lists a provider that has no table. The checked-in order is:

| Priority | Provider     | Asked unless                                 | Request                                                                                                             |
| -------- | ------------ | -------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| 1        | Exa          | `[search.providers.exa] api_key` is empty    | `POST /search` with `x-api-key`, `numResults` and `contents.highlights.maxCharacters` of `[search] highlight_chars` |
| 2        | Tavily       | `[search.providers.tavily] api_key` is empty | `POST /search` with `Authorization: Bearer`, `max_results`, `search_depth: "basic"`, no answer, no raw page         |
| 3        | Brave        | `[search.providers.brave] api_key` is empty  | `GET /res/v1/web/search?q&count` with `X-Subscription-Token`                                                        |
| 4        | SearXNG      | `[search.providers.searxng] url` is empty    | `GET /search?q&format=json`, the self-hosted one (blacksite-homelab#48)                                             |
| 5        | Public sites | never skipped                                | OpenAlex, arXiv, GitHub, Wikipedia and Stack Overflow, all at once                                                  |

A provider fails when it has no key or URL, answers with any status but 2xx, such as 401 for a bad key, 402 when Exa's credits run out, 432 or 433 when Tavily's plan or pay-as-you-go limit is reached, or 429 when a rate limit or Brave's quota is, doesn't answer in full within `[search] timeout`, or sends an answer that can't be read. SearXNG also fails when it finds nothing, as a self-hosted one does while the engines it asks block it. Then the next one is asked. Google and Bing are never asked.

Each result's preview is a short passage, never the page: Exa's highlights and Tavily's up to three passages, each joined by `[...]`, Brave's description, SearXNG's content and each public site's abstract, description or vote count.

The public sites need no key, and `[search.public_sites]` holds each one's URL; a site left out of it is not searched. Which one fits can't be told from the query without guessing, so all of them are asked at once and their results are interleaved, one from each in turn, up to the number asked; each result names its `site`. They fail together only when every one fails. When every provider has failed, the tool's result is an error, `Search failed.` followed by each provider's failure, and nothing is stored.

#### Reranking

With `[rerank] url` set, the MCP server asks the provider for `[search] rerank_depth` results (20) instead of `count`, drops every result whose URL an earlier one has, and sends the reranker the query and, for each result, its title and its preview cut at `[rerank] max_chars` (2000) characters, as `POST {url}/rerank` with `[rerank] api_key` as a bearer token when set. `[rerank] api` picks the API: `tei`, Hugging Face's text-embeddings-inference (TEI), takes `query`, `texts` and `truncate: true` and answers `[{"index", "score"}]`; `cohere`, Cohere's rerank API, which Novita, Jina, SiliconFlow and vLLM also serve, takes `model` (`[rerank] model`), `query` and `documents` and answers `{"results": [{"index", "relevance_score"}]}`. The MCP server returns the top `count` results by score. When the reranker answers with any status but 2xx, sends an answer that can't be read or takes longer than `[rerank] timeout`, the MCP server logs a warning and returns the first `count` results in the provider's order. `rerank_depth` is at most `[search] max_provider_results` (20), the most Tavily and Brave return. With the URL empty, reranking is off: the MCP server asks the provider for `count` results and only drops repeated URLs. The checked-in URL is empty, since no deployment runs a reranker yet; see [running the Zumi API](../development/getting-started.md) for the local one. The reranker is one call in `src/search/rerank.rs`, which returns the results' indexes best first. The plan is the same model, `bge-reranker-v2-m3`, from a cloud host first (Novita: `url = "https://api.novita.ai/v3/openai"`, `api = "cohere"`, `model = "baai/bge-reranker-v2-m3"`, key in `ZUMI_API_RERANK__API_KEY`), then TEI when self-hosted, so the scores don't change on the move.

The model is `BAAI/bge-reranker-v2-m3`, a cross-encoder that reads the query and each preview together. On an Apple M-series CPU it scores 20 previews of about 2000 characters, 435 tokens each, in about 4 seconds, and 1000-character previews in about 2 (PyTorch, warm); it needs about 2.4 GiB of memory, and TEI's CPU image is killed for want of memory while loading it in a Docker VM with about 3.5 GiB free.

#### Time and text

`[search] timeout` (4s) bounds each request to a provider, from connecting to the last byte, the public sites' included. The providers before the public sites are asked in turn and the public sites at once, so with the checked-in order a search takes at most five timeouts, 20s, then `[rerank] timeout` (5s), and a call with an `Idempotency-Key` adds at most two `[database] acquire_timeout` waits, 29s in all. Keep that under the harness's `[mcp] timeout_s` (30s), its longest wait on the MCP server, or the harness gives up on a search that would still have answered.

The answer's text, for the model, starts with the query and the provider, then lists each result with its title, URL, its site for the public sites, and its `Snippet`, cut at `[search] max_text_chars` (500) characters, shorter than what the reranker reads. SearXNG's provider line says its results are fallback quality. `structuredContent` holds `provider` (`exa`, `tavily`, `brave`, `searxng` or `public_sites`), `fallbackQuality`, true only for SearXNG, `results`, each with `title`, `url`, `text` and, from the public sites, `site`, and `tried`, every service the search asked, which the harness counts and prices: each with its `provider`, whether it `failed`, and how many `results` it returned, before repeated URLs were dropped. A provider without a key or URL was never asked, so it isn't in it. The reranker is the last, as `cohere`, when `[rerank] api` is `cohere`, with the number of results it was sent; TEI is self-hosted and costs nothing, so it is left out. A search every provider failed holds only `tried`.

The Exa, Tavily and Brave keys are the only search credentials, and they live in the Zumi API's environment as `ZUMI_API_SEARCH__PROVIDERS__EXA__API_KEY`, `ZUMI_API_SEARCH__PROVIDERS__TAVILY__API_KEY` and `ZUMI_API_SEARCH__PROVIDERS__BRAVE__API_KEY`; the harness holds none.

## Scheduled jobs

The user asks Zumi in chat for something at a later time, Zumi calls `create_schedule`, and the job runs then, whether the app is open or not. Its answer arrives in the general chat. The app's Schedule page lists the jobs and edits, pauses and deletes them. It can't add one.

A job says what to do (`task`), when, and in which IANA timezone. `when` is one of three values, each with one time of day, so nothing runs more often than daily:

| `when`                                                           | Runs                                                                          |
| ---------------------------------------------------------------- | ----------------------------------------------------------------------------- |
| `{"repeats":"once","date":"2027-01-05","time":"08:00"}`          | Once, then the job is done                                                    |
| `{"repeats":"weekly","days":["monday","friday"],"time":"08:00"}` | On those days of the week; all seven for daily                                |
| `{"repeats":"monthly","day":31,"time":"08:00"}`                  | On that day of the month, or the last day of a month that is too short for it |

`jiff` works out the next run in the job's timezone. A time a clock change skips runs that much later, and a time it repeats runs the first time only.

| Route                        | Does                                                                                                                                                                                                              |
| ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /api/schedules`         | The user's jobs, the next to run first: `id`, `task`, `when`, `timezone`, `status` (`on`, `paused`, `done`, or `missed` for a one-off that couldn't start), `nextRunAt`, `lastRun` (`at` and `result`), `version` |
| `PATCH /api/schedules/{id}`  | Takes the `version` the app read and any of `task`, `when`, `timezone` and `enabled`, and answers the job                                                                                                         |
| `DELETE /api/schedules/{id}` | Deletes the job and answers it                                                                                                                                                                                    |

Another user's job is a 404. A `version` that is no longer the job's answers 409 `{"code":"job_changed"}`, so an edit never overwrites what Zumi or another window changed. A time that has passed answers 422 `{"code":"time_passed"}`, any other bad value 422 `{"code":"invalid_request"}`, and a Postgres that can't be reached 503 `{"code":"schedules_unavailable"}`.

The MCP server's `create_schedule`, `list_schedules`, `update_schedule` and `delete_schedule` do the same for Zumi, for the run's user. They need the `schedule` scope. A bad value comes back as an error that says what to change. A user has at most `[schedules] max_per_user` jobs, done ones included, each of at most `max_task_chars` characters.

### Starting a due job

Every `[schedules] check_every`, each API process leases the due jobs one at a time with `FOR UPDATE SKIP LOCKED`, so two processes never take the same one. The lease commits before anything starts. It adds a row to `schedule_runs` with a new run id, and moves the job's `next_run_at` on, counted from now, so a job missed while the service was down runs once, late, and then goes on as before. The run then starts with that id, and the harness answers the same id with the run it has, so a start that is tried again never makes a second run.

```mermaid
sequenceDiagram
  participant L as Zumi API loop
  participant D as schedules, schedule_runs
  participant K as Keycloak
  participant H as Harness
  L->>D: lease a due job: a new run, status starting, and the next time
  L->>K: refresh the user's offline token with scope=openid app
  K-->>L: app token
  L->>H: POST /threads {kind: general}, token exchanged for zumi-harness
  L->>H: POST /runs, the recorded run id, the job's task, forwardedProps source=schedule, timezone and the user's settings
  H-->>L: the run is recorded, and waits its turn behind a running one
  L->>D: status started
```

A start that fails is tried again every `retry_every` with the same run id, `start_attempts` times in all, also after a restart. Then its status is `unavailable`. A user whose offline token no longer works gets `sign_in_needed` at once. Either way a job that repeats stays on for its next time, and a one-off is `missed` until it gets a new one. A job holds no token.

`lastRun` is the job's newest row in `schedule_runs`, and `lastRun.result` its `status`: `starting`, `started`, `worked`, `failed`, `stopped`, `sign_in_needed` or `unavailable`. How a started run ended is read from the harness when the app lists the jobs, and kept.

Pausing clears the next run and stops a start that waits for another try. A new time stops such a start too. Resuming, or a new time, counts the next run from now, so what was missed while paused doesn't run. A job that is deleted or paused in the moment its run starts may still run that once.

## Source refreshes

When a source the user's notes cite changed, their notes need another look, by a run that acts as the user. The harness can't start one, since only this service holds the user's offline token. So it publishes `{"userId","sourceId"}` on the NATS subject `citations.refresh`, whose schema is `lib/nats/citations.refresh.schema.json`, and this service starts the run (see [Refreshing sources](../../../harness/docs/architecture/overview.md#refreshing-sources) in the harness).

```mermaid
sequenceDiagram
  participant H as Harness
  participant N as NATS JetStream
  participant R as Zumi API refreshes
  participant K as Keycloak
  H->>N: citations.refresh {userId, sourceId}
  N->>R: to one process
  R->>K: refresh the user's offline token with scope=openid app
  K-->>R: app token
  R->>H: POST /threads {kind: background, subject: source_refresh}, token exchanged for zumi-harness
  R->>H: POST /runs, a run id made from the message, forwardedProps source=schedule, refresh=sourceId and the user's settings
  H-->>R: the run is recorded
  R->>N: acknowledge
```

- **One reader for each message.** Every process pulls from one durable consumer, `[nats] citations_refresh_consumer`, one message at a time. The stream is a work queue, so a message waits there while no process runs and goes once it is acknowledged, which happens when the harness has the run.
- **Duplicates.** The run's id is a UUID made from the source, the user and the message's `Nats-Msg-Id`, so a message that arrives again asks for the same run, and the harness answers that id with the run it has.
- **The run.** It starts the way a scheduled job's does, through `Harness::start_run`. Its `source` is `schedule`, so it always waits its turn on the user's refresh thread, also when their preference is to steer. Otherwise a second source's refresh could join a run about the first.
- **Failures.** When Keycloak or the harness can't be reached or answers an error, the message comes back after `[nats] retry_every` (1 minute), for as long as it takes. It also comes back when it isn't answered within `ack_wait` (2 minutes), as when the process stops. A message that can't be read, one whose user has no usable sign-in and one the harness calls invalid are dropped with a log line. The harness sends an unfinished refresh again once a day, a few times.
- **Who may publish.** Only the harness. The service starts the run as whatever user the message names, with a fixed text on that user's refresh thread, so NATS needs a login wherever others can reach it. The one in Compose has none and is published on `127.0.0.1` only.
- **NATS.** The harness creates the stream. While NATS can't be reached or the stream isn't there yet, the service logs it, tries again every `retry_every` and answers requests as usual. Without a `[nats] url` it reads nothing.

`[nats]` holds `url`, `credentials`, the path to a `.creds` file such as a Synadia Cloud user's, `citations_refresh_stream`, which must be the harness's name for the stream, `citations_refresh_consumer`, `ack_wait` and `retry_every`. An empty `url` or `credentials` counts as not set. Use a `nats` or `tls` URL: the build leaves out `async-nats`'s WebSocket support.

## Skills & MCP

The app's Skills & MCP page lists what Zumi can use, installs or removes a skill, and connects or disconnects an account. `catalog.yaml` lists the items in the order the page shows them, and `catalog/skills/<id>/` holds each skill's files. The Docker image has both, at the path in `[marketplace] catalog`. An item is one of:

- **A built-in.** What Zumi can already do, such as quizzes, marked `built_in: true`. It is always on, is never stored for a user and has no files here.
- **An MCP server.** Its address, the provider whose account it needs, the OAuth scopes it needs and the exact tools Zumi may use: under `tools` those that only read, and under `writes` those that change something, each with the `arguments` it is offered with.
- **A skill.** Instructions only, in a `SKILL.md` with the front matter of the [Agent Skills](https://agentskills.io) format. Its `digest` pins its files.

The service reads the catalog when it starts, and doesn't start when it is malformed: an unknown key or kind, an id used twice, an empty field, a provider without an adapter, a server not on https, a tool named like another item's or one of the MCP server's own, a skill whose folder is missing or whose front matter has another name, or a digest that doesn't match the files. The digest is the SHA-256 of one line per file, sorted by path, each `sha256:<the file's SHA-256>`, two spaces and the path. After changing a skill, raise its `version`, start the service or run the tests, and copy the digest the error gives into the catalog.

| Route                                      | Does                                                                                                                                          |
| ------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /api/marketplace`                     | The catalog's items, each with the user's `status`: `built_in`, `available`, `active`, `update_available`, `reconnect_needed` or `not_set_up` |
| `PUT /api/marketplace/{id}`                | Installs or updates the item at the `version` the user approved, connects it when the body has an `authorization`, and answers it             |
| `POST /api/marketplace/{id}/authorization` | Answers `{"url"}`, the provider's consent page for `redirectUri`, `codeChallenge` and `state`                                                 |
| `DELETE /api/marketplace/{id}`             | Removes or disconnects the item and answers it, also when it wasn't installed                                                                 |

A `version` that is no longer the catalog's answers 409 `{"code":"item_changed"}`, so nobody approves permissions they didn't see. Installing or removing a built-in answers 409 `{"code":"built_in"}`, an unknown item 404 `{"code":"not_found"}`, any other bad body 422 `{"code":"invalid_request"}`, and a Postgres that can't be reached 503 `{"code":"marketplace_unavailable"}`.

An install keeps the skill's files and digest beside its version in `marketplace_installs`, so a user stays on the version they approved after the catalog moves on, until they update. A skill the catalog no longer has is not listed or served, and its row stays.

```mermaid
sequenceDiagram
  participant A as Tauri app
  participant P as Zumi API
  participant D as marketplace_installs
  participant H as Harness
  A->>P: PUT /api/marketplace/daily-plan {"version": "1.0"}, app token
  P->>D: the version, digest and files
  P-->>A: the item, active
  Note over H: the user's next run starts
  H->>P: skills/list, resources/read at /api/mcp, run token, Run-Id
  P->>D: the user's installs
  P-->>H: each skill's front matter, digests and text
  H->>H: refuse a file that doesn't match its digest
```

### Connected accounts

Gmail, Google Calendar and Google Drive are MCP servers Google runs, which need the user's Google account. `connections` keeps one account per user and provider, shared by the provider's items.

What differs between providers is behind the `Provider` trait in `src/connections/domain.rs`: its id and name, whether this Zumi has its client, the consent page's URL, redeeming a code, which also names the account, refreshing, revoking, and whether revoking one token ends the whole account's access, as it does at Google. A provider may issue no refresh token, give no expiry and have no scopes. `src/connections/google.rs` is the first adapter. Storing, refreshing, the routes and the MCP server know only the trait. To add a provider, write its adapter file, add it to `providers()` with its client's settings, and add its items to `catalog.yaml`. An adapter for a provider that needs RFC 8707's `resource` parameter adds it itself; Google doesn't document it, so ours doesn't send it.

```mermaid
sequenceDiagram
  participant A as Tauri app
  participant P as Zumi API
  participant B as System browser
  participant G as Provider
  A->>A: listen on a loopback port, make the PKCE verifier and state
  A->>P: POST /api/marketplace/gmail/authorization {redirectUri, codeChallenge, state}
  P-->>A: {url}: the consent page, with the item's scopes and those of the connected ones
  A->>B: open the url
  B->>G: the user picks the account and allows it
  G-->>A: http://127.0.0.1:<port>?code&state
  A->>P: PUT /api/marketplace/gmail {version, authorization: {code, codeVerifier, redirectUri}}
  P->>G: redeem the code
  G-->>P: access and refresh token, scopes, account
  P->>P: check the scopes and the account, encrypt, store
  P-->>A: the item, active
```

- **The code can't link someone else.** Google sends it to a loopback port, so only the app that opened the page gets it, and the app redeems it with its own user's token. A consent link sent to another person connects nothing. The service takes only `http://127.0.0.1:<port>` as the redirect address, with no path, and passes it on unchanged.
- **Scopes.** The page asks for the item's scopes and those of the provider's items the user already connected, since the new tokens replace the old ones. When the user leaves one unticked, or the code is refused, nothing is stored and the answer is 422 `access_not_granted`.
- **One account.** Connecting an item with another account than the provider's other items use answers 409 `other_account`.
- **Updates.** An update sends only the `version`. When the new version needs scopes the saved access lacks, it is installed and the item is `reconnect_needed`. A new version's added tools are offered only after the update.
- **Tokens.** Both are encrypted together with AES-256-GCM under `[sign_in] offline_token_encryption_key`, with the user and provider as associated data, so a row can't be moved to another of either. An access token with less than a minute left is refreshed first. Calls at the same time wait for one refresh on a lock in the process, one per user and provider, and hold no database connection while the provider answers. The refresh runs to its end and is stored even when the call that asked for it gave up, since the provider may have replaced the refresh token. An account without a refresh token uses its access token until the server refuses it.
- **Reconnecting.** When the provider refuses the refresh, the server refuses a token that can't be refreshed, or the tokens can't be decrypted, the account is marked and its items are `reconnect_needed` until the user connects one again. A provider that can't be reached marks nothing.
- **Disconnecting.** Disconnecting the provider's last item deletes the account's row, then revokes its refresh token, or its access token when it has none. A grant that was redeemed but couldn't be stored is revoked too, and logged. The row goes even when the provider can't be reached, which is logged. Access that another item, or another user of this Zumi with the same account, still uses is not revoked at a provider like Google, where revoking one token ends every token of the account.
- **Errors.** A provider with no client id and secret answers 409 `not_set_up`, and one that fails or doesn't answer 502 `provider_unavailable`.

## Observability

The `telemetry` crate sends logs to stderr as JSON (`[observability] log_format = "json"`) or text, filtered by `log_level`. With `tracing_enabled`, spans at `trace_level` and above go over OTLP HTTP to `otlp_endpoint`, which is the collector in Docker, tagged with the service name, version and environment. With `metrics_enabled`, how long each HTTP request took and how large it was go there too. Every request has a span, and one with a W3C `traceparent` header joins the caller's trace. Starting a due job is a `scheduled run` span. Starting a source's refresh is a `source refresh` span, which starts a trace of its own. Every call to the harness carries the current span's `traceparent`, so the harness joins the trace.

## Stopping

On SIGINT or SIGTERM the service stops accepting connections and waits for open requests to finish. `[app] request_timeout` limits every request, and one that takes longer gets a 408, so a stuck request can't hold up the stop. A client that never finishes sending its headers, or stops reading its answer, still can, until Docker kills the container. The stream of a code run ends as soon as the service is asked to stop, and the app says the run was lost. The background loops start no new pass from the moment it is asked to stop, and the service waits up to `shutdown_timeout` for them, the tool calls and the other tasks still running. The traces go out last, so they include whatever was cancelled. Docker kills a container 10 seconds after asking it to stop, so `docker-compose.yaml` sets `stop_grace_period` to 2 minutes 30 seconds. Raise it together with `request_timeout` and `shutdown_timeout`.

## Postgres

The service owns the `zumi_api` schema. `migrate` creates the schema and sqlx's `_sqlx_migrations` table, then applies the migrations: `tool_idempotency_keys` (see [Rerun dedupe](#rerun-dedupe)), then the `auth` module's three tables, then `schedules` and `schedule_runs`, then `marketplace_installs`, then `connected_accounts`, then `preferences`.

| Table                   | Columns                                                                                                                                                                                                          | Holds                                                                                                                                         |
| ----------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `offline_tokens`        | `user_id` (key), `ciphertext`, `nonce`, `updated_at`                                                                                                                                                             | Each user's offline token, encrypted                                                                                                          |
| `sessions`              | `id` (key), `user_id`, `token_hash` (unique, SHA-256), `created_at`, `last_used_at`, `expires_at`                                                                                                                | One row per app sign-in                                                                                                                       |
| `run_grants`            | `id` (key, the harness's run id), `user_id`, `scope`, `created_at`, `ended_at`                                                                                                                                   | Each run that may get run tokens, and when it ended                                                                                           |
| `schedules`             | `id` (key), `user_id`, `task`, `timing` (JSON), `timezone`, `enabled`, `next_run_at`, `version`, `created_at`                                                                                                    | Each scheduled job and when it runs next                                                                                                      |
| `schedule_runs`         | `id` (key, the harness's run id), `schedule_id` (deleted with its job), `status`, `attempts`, `run_after` (when a start is tried again), `created_at`                                                            | Each time a job ran, one row per time                                                                                                         |
| `marketplace_installs`  | `id` (key), `user_id`, `kind`, `item_id` (unique per user), `version`, `digest`, `files` (JSON), `tools`, `approved_at`                                                                                          | Each item a user installed or connected, with the files or tools they approved                                                                |
| `connected_accounts`    | `user_id` and `provider` (key), `account`, `scopes`, `tokens`, `nonce`, `expires_at` (none when the provider doesn't say), `reconnect_needed`, `linked_at`                                                       | The account a user connected at each provider, its tokens encrypted                                                                           |
| `preferences`           | `user_id` (key), `approvals` (`ask`, `auto` or `always_approve`), `follow_up` (`queue` or `steer`), `capabilities_off`, `always_allowed_tools`, `daily_limit` (none for the default), `created_at`, `updated_at` | Each user's preferences, from their first save                                                                                                |
| `tool_idempotency_keys` | `user_id` and `tool_call_id` (key), `tool`, `arguments` (JSON), `response` (JSON), `created_at`                                                                                                                  | Each tool call a rerun repeats: a result of the MCP server's own tools, or a connected item's call that writes or waits for the user's answer |

Nothing deletes expired sessions or old runs yet.
