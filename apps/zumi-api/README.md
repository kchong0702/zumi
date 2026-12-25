# Zumi API

The Zumi API is the app's backend for everything that isn't a live run. It is written in Rust. It completes the app's sign-in, keeps the user's Keycloak offline token encrypted, and hands the harness short run tokens that Keycloak issues for the user, so long and recovered runs keep acting as the user. It opens the user's threads and serves their chat history: it checks the app's Keycloak token, exchanges it for a harness token and opens and reads the user's threads and messages from the Zumi harness, which stays their only store. It lists the user's deep research that waits or runs, and reads and saves the user's queue or steer preference on the harness the same way. It also serves the MCP server at `/api/mcp`, which holds the tools that need credentials, starting with `web_search`, and the tools that schedule jobs. It keeps the user's scheduled jobs and starts each one when it is due, and starts a run that updates the user's notes when a source they cite changed. It lists the skills and MCP servers the user can add, keeps the Google account they connect, and gives their runs the skills and tools they added. It gives each run a short token for its user's wiki on Gitea, serves the wiki's notes, the user's topic levels and their quick check answers to the app, and keeps the raw files of the sources runs read in a private bucket, which only their user can open.

- [Architecture](docs/architecture/overview.md): the routes, errors, sign-in and run tokens, wiki tokens, notes, source files, MCP server and schema.
- [Getting started](docs/development/getting-started.md): locally, in Docker Compose, migrations and checks.
- [Coding guidelines](docs/development/coding-guidelines.md): how the Rust code is written.

```bash
pnpm exec nx run zumi-api:migrate
```

```bash
pnpm exec nx run zumi-api:dev
```
