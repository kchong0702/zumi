# Zumi API

The Zumi API is the app's backend for everything that isn't a live run. It is written in Rust. It completes the app's sign-in, keeps the user's Keycloak offline token encrypted, and hands agents short run tokens that Keycloak issues for the user, so long and recovered runs keep acting as the user. It serves the user's chat history: it checks the app's Keycloak token, exchanges it for a harness token and reads the user's threads and messages from the Zumi harness, which stays their only store. It also serves the MCP hub at `/api/mcp`, which holds the tools that need credentials, starting with `web_search`.

- [Architecture](docs/architecture/overview.md): the routes, errors, sign-in and run tokens, MCP hub and schema.
- [Getting started](docs/development/getting-started.md): locally, in Docker Compose, migrations and checks.
- [Coding guidelines](../channel-service/docs/development/coding-guidelines.md): the Rust guidelines it shares with the channel service.

```bash
pnpm exec nx run zumi-api:migrate
```

```bash
pnpm exec nx run zumi-api:dev
```
