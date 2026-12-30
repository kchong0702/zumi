# Zumi

Zumi is a personal assistant that remembers you. This repository is an Nx monorepo that holds every service behind it.

## Layout

| Path                   | Holds                                                                                           |
| ---------------------- | ----------------------------------------------------------------------------------------------- |
| `apps/`                | The services, one Nx project each                                                               |
| `apps/channel-service` | The Rust service the apps talk to over one WebSocket each                                       |
| `apps/zumi-api`        | The Rust service the apps read chat history from over `/api`                                    |
| `lib/`                 | Shared code: `agent-runtime`, `keycloak-auth`, `telemetry`, `z0-guardrail` and the NATS schemas |
| `infra/keycloak`       | The Keycloak realm every service signs users in with                                            |
| `infra/otel-collector` | The OpenTelemetry Collector config the services send traces to                                  |
| `scripts/`             | Bootstrap and commit-policy scripts                                                             |
| `docker-compose.yaml`  | Shared infrastructure: the collector and Postgres                                               |

## Prerequisites

- Node 24 and pnpm 11 (`corepack enable`)
- [uv](https://docs.astral.sh/uv/) for the Python services
- [rustup](https://rustup.rs/) for the Rust crates; it installs the toolchain `rust-toolchain.toml` pins
- Docker
- [mise](https://mise.jdx.dev/) for Java and Maven (`mise install`), which the Keycloak theme's build needs

## Getting started

```bash
pnpm install
```

```bash
pnpm run bootstrap
```

```bash
pnpm run infra:up
```

```bash
pnpm run dev
```

- `pnpm install` installs Nx, oxfmt and the Git hooks.
- `pnpm run bootstrap` copies `.env.example` to `.env`, installs Python into `.python/` if needed, syncs the uv workspace and runs each project's `bootstrap` target.
- `pnpm run infra:up` starts the OpenTelemetry Collector and Postgres. Postgres listens on `127.0.0.1:5433`, set by `POSTGRES_HOST_PORT`.
- `pnpm run dev` starts every service's `dev` target.

## Checks

`pnpm run lint`, `pnpm run test` and `pnpm run format:check` run each target across every project with Nx. CI runs the same targets on every push and pull request.

## Tracing

Services send OpenTelemetry traces and metrics over OTLP to the collector on `127.0.0.1:4317` (gRPC) and `127.0.0.1:4318` (HTTP). The collector adds `deployment.environment` and prints what it receives with its debug exporter. `infra/otel-collector/config.yaml` reads every setting from the `COLLECTOR_*` variables in `.env`.

## Sign-in

Keycloak signs Zumi's users in and issues the tokens every service checks. It runs from the root `docker-compose.yaml` and imports the `zumi` realm from `infra/keycloak/realm/zumi-realm.json` on its first start. Its sign-in pages use the `zumi` login theme from `apps/keycloak-theme`.

### Running Keycloak

From the repository root, build the login theme first. It needs Java and Maven from `mise.toml`:

```bash
mise exec -- pnpm nx run keycloak-theme:build
```

```bash
docker compose up -d --wait keycloak
```

- This starts Postgres and Keycloak and waits until Keycloak is ready. Keycloak listens on `http://localhost:8180`, set by `KEYCLOAK_HOST_PORT`, and keeps its tables in Postgres's `keycloak` schema, which `infra/postgres/init/01-schemas.sql` creates when the Postgres volume is first made. It loads the theme from `apps/keycloak-theme/dist_keycloak` when it starts. Without that build it logs `Failed to find LOGIN theme zumi` and shows its built-in pages. After rebuilding the theme, run `docker compose restart keycloak`. A Keycloak that ran before the theme keeps its old `zumi` realm, since `--import-realm` skips a realm that exists: set the login theme to `zumi` under Realm settings → Themes, or drop the `keycloak` schema so the realm, with its password rule and client names, is imported again.
- The admin console is at `http://localhost:8180/admin`, with `KEYCLOAK_ADMIN_USERNAME` and `KEYCLOAK_ADMIN_PASSWORD` from `.env`.

`.env.example` holds local development values for the admin login and the client secrets. Set real ones anywhere else.

### The realm

`zumi` allows sign-up with an email as the username, password reset and remember-me. Passwords need at least 8 characters (`length(8)`). Access tokens last 5 minutes. Offline sessions, for apps that stay signed in, last 30 days idle.

| Client            | Kind                                           | Used by                                        | Can                                                                                                    |
| ----------------- | ---------------------------------------------- | ---------------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| `zumi-app`        | confidential, Authorization Code + PKCE (S256) | the apps open sign-in; the Zumi API redeems it | sign the user in; the Zumi API keeps the offline token and refreshes it narrowed, for the app or a run |
| `zumi-channel`    | confidential, service account                  | the channel service                            | exchange a user's app token for one for `zumi-harness`; get its own token for `zumi-api`               |
| `zumi-api`        | confidential, service account                  | the Zumi API                                   | exchange a user's app token for one for `zumi-harness`                                                 |
| `zumi-harness`    | confidential, service account                  | the Zumi harness                               | exchange a user's harness token for one for `zumi-connectors` or `zumi-api`; ask for run tokens        |
| `zumi-connectors` | audience only                                  | the connectors MCP service                     | nothing; tokens are issued for it                                                                      |

- **Login pages.** The realm's login theme is `zumi`. The pages show the name of the client the user signs in to, so `zumi-app` has the Name "Zumi". See `apps/keycloak-theme/README.md`.
- **Redirects.** `zumi-app` redirects to `zumi://auth/callback` (the app's deep link) or `http://127.0.0.1/callback` on any port (a native app's loopback listener, as RFC 8252 allows). It allows no browser origins. The app opens the login page in the system browser and sends the code it gets back, with its PKCE verifier, to the Zumi API, the only holder of the `zumi-app` secret (`KEYCLOAK_APP_CLIENT_SECRET`).
- **Audiences.** Each audience comes from a client scope holding an audience mapper: the optional `app` scope on `zumi-app` adds `zumi-channel` and `zumi-api`, so one app token works for both services; `zumi-harness-audience` on `zumi-channel` and `zumi-api`; `zumi-api-audience` on `zumi-channel`, so the channel service's own token reaches the Zumi API's settings routes; and `zumi-connectors-audience` and `zumi-api-audience` on `zumi-harness`, so the harness's own token reaches the Zumi API. Keycloak's standard token exchange only issues audiences the requesting client's scopes grant, so neither the channel service nor the Zumi API can get a connectors token.
- **Tool scopes.** The optional `search`, `browse`, `schedule` and `connections` scopes on `zumi-app` each add the custom audience `zumi-mcp`, the Zumi API's MCP server, and name themselves in the token's `scope` claim. No default scope carries `zumi-mcp`, and no service can exchange for it.
- **Offline tokens.** Sign-in asks `openid offline_access app search browse schedule connections`. The Zumi API keeps the offline token and refreshes it as `zumi-app` with a narrower `scope`: `openid app` gives an app token for `zumi-channel` and `zumi-api`, and `openid search` gives a run token for `zumi-mcp` whose scope holds `search` and not `browse`. A scope the sign-in didn't grant is `invalid_scope`. A disabled user's refresh is `invalid_grant` "User disabled", and so is one after the user's access to `zumi-app` is removed ("Offline user session not found"). OIDC logout and the admin's sign-out leave offline tokens working. Each sign-in with `offline_access` makes its own offline session, and revoking one offline token ends only its own. Measured on 26.8.2. An offline token's own `exp` is 30 days after it was issued (`offlineSessionIdleTimeout`), and each refresh hands back a new one with the full grant, so the Zumi API keeps the newest. A user who keeps using Zumi never signs in again; one whose app goes unused for the Zumi API's `[sign_in] session_idle` (30 days) does.
- **User claims.** The user profile adds `zoneinfo` (an IANA time zone) and `country` (ISO 3166-1 alpha-2) next to the built-in `locale`. The `profile` and `address` scopes put them in tokens as the standard OIDC claims `zoneinfo`, `locale` and `address.country`.
- **Token exchange.** `zumi-channel`, `zumi-api` and `zumi-harness` have "Standard token exchange" on (`standard.token.exchange.enabled`). An exchanged token keeps the user as `sub` and names the exchanging client as `azp`, and it expires with the token it came from.

```mermaid
sequenceDiagram
  participant A as Tauri app
  participant K as Keycloak
  participant P as Zumi API (zumi-app secret, zumi-api)
  participant C as channel service (zumi-channel)
  participant Z as Zumi harness (zumi-harness)
  participant M as connectors (zumi-connectors)
  A->>K: system browser: sign in as zumi-app, PKCE, scope openid offline_access app search browse schedule connections
  K-->>A: code
  A->>P: POST /api/auth/session {code, codeVerifier, redirectUri}
  P->>K: redeem the code as zumi-app, then refresh with scope=openid app
  K-->>P: offline token; app token aud=[zumi-channel, zumi-api], azp=zumi-app, sub=user
  P-->>A: session token and app token
  A->>C: request with the app token
  C->>K: exchange it (audience=zumi-harness)
  K-->>C: token aud=zumi-harness, azp=zumi-channel, sub=user
  C->>K: client credentials as zumi-channel
  K-->>C: token aud=[zumi-harness, zumi-api], client_id=zumi-channel
  C->>P: GET /api/users/{userId}/settings with that token
  C->>Z: start a run with the exchanged token and the settings
  Z->>K: exchange it (audience=zumi-connectors)
  K-->>Z: token aud=zumi-connectors, azp=zumi-harness, sub=user
  Z->>M: MCP call with that token
  Z->>K: client credentials as zumi-harness
  K-->>Z: token aud=zumi-api, client_id=zumi-harness
  Z->>P: POST /api/run-tokens {runId, userId}
  P->>K: refresh the user's offline token with scope=openid search browse schedule connections
  K-->>P: run token aud=zumi-mcp, scope search browse schedule connections, sub=user
  P-->>Z: run token
  Z->>P: MCP call to /api/mcp with the run token and Run-Id
```

Every service checks tokens itself, against Keycloak's JWKS at `http://localhost:8180/realms/zumi/protocol/openid-connect/certs`, cached and fetched again only for an unknown key ID. The issuer is always `http://localhost:8180/realms/zumi` (`KEYCLOAK_URL`), including for services that reach Keycloak inside the Docker network.

### Changing the realm

Keycloak imports `infra/keycloak/realm/zumi-realm.json` only when the realm doesn't exist yet, and ignores it after that. To change the realm:

1. Make the change in the admin console.
2. Export it: `Realm settings` → `Action` → `Partial export`, with clients, groups and roles.
3. Replace each confidential client's masked secret with its `${KEYCLOAK_..._CLIENT_SECRET}` placeholder, drop the `org.keycloak.keys.KeyProvider` components so each environment generates its own keys, and save it over `infra/keycloak/realm/zumi-realm.json`.
4. Check the file from scratch: drop and recreate the `keycloak` schema, start Keycloak, and sign in.

An existing local Keycloak keeps the realm it imported first, so a realm change that someone else made, such as one pulled with a branch, doesn't reach it. To import `infra/keycloak/realm/zumi-realm.json` again, stop Keycloak, drop and recreate its schema, then start it. This deletes every user, session and offline token in the local realm, so sign in again afterwards:

```bash
docker compose stop keycloak
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "DROP SCHEMA keycloak CASCADE; CREATE SCHEMA keycloak;"'
docker compose up -d --wait keycloak
```

## Commits

The Git hooks run oxfmt, Ruff and rustfmt on staged files and check every commit message: Conventional Commits with the Nx project as the scope, and no AI attribution. `scripts/workflows/check-ai-attribution.mjs` holds that policy, and CI runs it on every push and pull request.
