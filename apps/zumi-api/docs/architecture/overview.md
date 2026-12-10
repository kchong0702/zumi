# Zumi API architecture

The Zumi API is the app's backend for everything that isn't a live run. It is written in Rust. Today it serves the user's chat history, read from the Zumi harness with a token exchanged for the harness. Settings, usage, memory edits, schedules, the marketplace, connected accounts and the MCP hub come later, each as its own module. Read this page before you change how the service is put together. Follow [the channel service's coding guidelines](../../../channel-service/docs/development/coding-guidelines.md) for the code itself, and [running the Zumi API](../development/running.md) to start it.

```mermaid
flowchart LR
  app[Tauri app] -- "GET /api/..., Keycloak token" --> history
  subgraph api[Zumi API]
    history[history]
  end
  history -- "JWKS, cached" --> keycloak[Keycloak realm zumi]
  history -- "token exchange, aud zumi-harness" --> keycloak
  history -- "GET /{agent}/threads..." --> harness[Zumi harness]
  api -.- schema[(zumi_api schema: migrations only)]
```

## Modules

The crate is one Cargo package, `zumi-api`, with a library and a thin binary.

| Module          | Holds                                                                                                |
| --------------- | ---------------------------------------------------------------------------------------------------- |
| `main.rs`       | The binary: reads `migrate`, `migrate down` or nothing from its arguments, then migrates or serves   |
| `lib.rs`        | `app()`, which builds the HTTP client, Keycloak and the router for `/health` and `/api`              |
| `config`        | `Config`, read from `config.toml`, then `.env`, then the environment                                 |
| `telemetry`     | `tracing` JSON or text logs, and OpenTelemetry traces over OTLP HTTP                                 |
| `schema`        | `Schema`: creates the `zumi_api` schema and applies the embedded migrations                          |
| `history`       | The chat history routes, the thread and message wire types, and the calls to the harness             |
| `keycloak-auth` | The workspace crate that checks app tokens (its `User` extractor) and exchanges them for the harness |

## Libraries

| Need            | Library                                                  | Also considered                                                                                        |
| --------------- | -------------------------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| HTTP server     | `axum` 0.8                                               | `actix-web`, which `keycloak-auth`'s extractor doesn't support                                         |
| Token check     | `keycloak-auth` (on `axum-keycloak-auth`)                | Already the workspace's crate for this                                                                 |
| HTTP client     | `reqwest` 0.12                                           | The version `keycloak-auth` takes, so one client serves Keycloak and the harness                       |
| Proxying        | A typed call per route with `reqwest`                    | `axum-reverse-proxy`, which forwards bodies untouched, so the harness's error text would reach the app |
| Postgres        | `sqlx` 0.9                                               | `tokio-postgres`, which has no pool or migrations; `diesel`, whose async support is a separate one     |
| Migrations      | `sqlx::migrate!`, reversible, embedded                   | `refinery`, which has no down migrations                                                               |
| Config          | `figment` with `dotenvy`                                 | `config`, which can't refuse unknown keys; `envy` with `toml`, two passes and no merge                 |
| Logs and traces | `tracing`, `tracing-opentelemetry`, `opentelemetry-otlp` |                                                                                                        |

## Chat history

The harness is the only store of threads and messages. The Zumi API keeps no copy: each request is checked, exchanged and sent on.

| Route                                           | Query                                     | Harness route                               |
| ----------------------------------------------- | ----------------------------------------- | ------------------------------------------- |
| `GET /api/{agent}/threads`                      | `kind`, `subject`, `limit`, `offset`      | `GET /{agent}/threads`                      |
| `GET /api/{agent}/threads/{thread_id}/messages` | `before` (an RFC 3339 time), `limit`      | `GET /{agent}/threads/{thread_id}/messages` |
| `GET /health`                                   | none; answers `{"status":"ok","version"}` | none                                        |

- **Threads.** A page of the user's threads with the agent, newest first: `[{"id","kind","subject","createdAt"}]`, where `kind` is `general`, `subject` or `deep_research`. The harness pages with `limit` (default 50, 1 to 100) and `offset`.
- **Messages.** The latest messages of one thread, oldest first: `[{"id","runId","role","content","createdAt"}]`, where `role` is `user` or `assistant`. To page back, send the oldest message's `createdAt` as `before`.
- **Agents.** Only the agents in `[harness] agents` (`zumi`, `sothoth`) can be read. Any other agent is 404 before the harness is called.
- **Query.** The service parses the query into types and sends only the fields the app sent. A query it can't parse, such as an unknown `kind`, is 422. The harness checks the ranges, such as `limit`, and its 422 is passed on as 422.

Errors are JSON `{"code","message"}` with a fixed message, never the harness's text, except the 401s the `keycloak-auth` extractor sends before a handler runs. The app signs in again on any 401:

- A missing or non-bearer token, or a valid token that isn't a user's (a service account's, or a `sub` that isn't a UUID), gets `WWW-Authenticate: Bearer` and no body.
- A token that fails the check (bad signature, expired, wrong audience) gets `WWW-Authenticate: Bearer error="invalid_token"` (RFC 6750 section 3.1) and `{"error":"invalid_token"}`.
- While the realm's keys can't be fetched, every request that carries a bearer token gets `WWW-Authenticate: Bearer` and an `{"error":...}` body, so a Keycloak outage asks every user to sign in again.
- A session that has ended gets `WWW-Authenticate: Bearer error="invalid_token"` and the `unauthorized` body below.

| Status | `code`                | When                                                                                                                  |
| ------ | --------------------- | --------------------------------------------------------------------------------------------------------------------- |
| 401    | none                  | No bearer token, or one that fails the check or isn't a user's, or Keycloak's keys can't be fetched                   |
| 401    | `unauthorized`        | The token passed the check but Keycloak refuses to exchange it because the user signed out                            |
| 404    | `not_found`           | An agent not in the list, a path that isn't valid UTF-8, a thread id that isn't a UUID, or a thread that isn't theirs |
| 422    | `invalid_request`     | A query the service or the harness can't accept                                                                       |
| 502    | `harness_unavailable` | Any other exchange failure, or the harness can't be reached, times out or answers otherwise                           |

## Tokens

`keycloak-auth` checks every app token locally: the RS256 signature against the realm's keys, the issuer `<public_url>/realms/<realm>`, that `aud` names `zumi-api` (`[auth] client_id`), `exp` and `nbf`, that `typ` is `Bearer` and that `sub` is a UUID, the user's Keycloak id. The `zumi-app` token carries both `zumi-channel` and `zumi-api` as audiences, so one token works for both services.

For each request, the service exchanges the app token with `Keycloak::exchange` as `zumi-api`, for `audience=zumi-harness` (`[harness] audience`). The harness sees the user as `sub` and `zumi-api` as `azp`, and refuses another user's thread with 404, which the service passes on. The app's token stays valid until it expires, even after the user signs out, but Keycloak then refuses to exchange it. Keycloak answers `400 invalid_request` for that and for a misconfigured exchange alike, so the service tells them apart by `error_description` (`Invalid token`, read by `ExchangeError::token_invalid`). A signed-out user gets 401 with `WWW-Authenticate: Bearer error="invalid_token"`, and any other refusal stays 502. Nothing billing-related goes in the token; billing will live in the service's own tables.

```mermaid
sequenceDiagram
  participant A as Tauri app (zumi-app)
  participant P as Zumi API (zumi-api)
  participant K as Keycloak
  participant Z as Zumi harness
  A->>P: GET /api/zumi/threads/{id}/messages?before&limit, Bearer app token
  P->>P: check the token (aud zumi-api); the agent is in the list
  P->>K: exchange it (audience=zumi-harness)
  K-->>P: token aud=zumi-harness, azp=zumi-api, sub=user
  P->>Z: GET /zumi/threads/{id}/messages?before&limit
  alt the user's thread
    Z-->>P: 200 messages
    P-->>A: 200 messages
  else another user's thread
    Z-->>P: 404
    P-->>A: 404 not_found
  end
```

## Postgres

The service owns the `zumi_api` schema. It has no tables yet: chat history needs none. `migrate` creates the schema and sqlx's `_sqlx_migrations` table, so the MCP hub's `tool_results` (#21) arrives as the first migration.
