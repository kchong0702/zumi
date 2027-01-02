# Getting started

The agent runtime needs Postgres. It needs the Rust toolchain that the root `rust-toolchain.toml` pins, which rustup installs on first use, and no `protoc`: `build.rs` compiles the protos with `protox`. Read [the architecture overview](../architecture/overview.md) for what it does.

## Locally

1. Run `pnpm exec nx run agent-runtime:bootstrap` once. It copies `lib/agent-runtime/.env.example` to `lib/agent-runtime/.env`, which holds the database URL, `AGENT_RUNTIME_DATABASE__URL`, and turns off `server.exit_with_parent` so the runtime stops on Ctrl-C instead of waiting for a parent.
2. Run `pnpm run infra:up`. It starts Postgres on `127.0.0.1:5433` (`POSTGRES_HOST_PORT`). When `POSTGRES_HOST_PORT` differs, set `AGENT_RUNTIME_DATABASE__URL` in `.env`.
3. Run `pnpm exec nx run agent-runtime:migrate`. It runs `cargo run -p agent-runtime migrate`, which creates the `agent_runtime` schema when missing and applies the embedded migrations. Run it again after you pull a new migration.
4. Run `cargo run -p agent-runtime` in `lib/agent-runtime`. It listens on `/tmp/agent-runtime.sock` (`server.socket`).

Settings come from `config.toml`, embedded in the binary, then from `AGENT_RUNTIME_<SECTION>__<KEY>` variables, such as `AGENT_RUNTIME_SERVER__SOCKET`. Each section is checked when the runtime starts.

To call it by hand, use [grpcurl](https://github.com/fullstorydev/grpcurl) with the protos:

```bash
grpcurl -plaintext -unix -import-path proto -proto agent_runtime/thread/v1/thread_service.proto \
  -d '{"thread_id":"0194a3b2-0000-7000-8000-000000000001"}' \
  /tmp/agent-runtime.sock agent_runtime.thread.v1.ThreadService/GetThread
```

## Migrations

To change a table, install the CLI once with `cargo install sqlx-cli --version 0.9.1 --locked --no-default-features --features rustls,postgres`, then run `cargo sqlx migrate add -r <name>` in `lib/agent-runtime` and write the SQL in the two files it creates. Name tables without a schema: the connection's `search_path` picks it. Keep each migration safe for the previous binary, since a rolling deploy runs both.

The compiler checks every query against the answers saved in `.sqlx/`, so a build needs no database. After you change a query or a table, run `pnpm exec nx run agent-runtime:prepare` and commit `.sqlx/`.

The `Migrations` GitHub workflow applies the migrations to a fresh Postgres, reverts them, applies them again and checks that `.sqlx/` matches the queries.

## Checks

From the root, `pnpm exec nx run-many -t lint format:check test -p agent-runtime` runs:

- `lint`: `cargo clippy -p agent-runtime --all-targets -- -D warnings`, with the workspace's `clippy::pedantic` lints.
- `format:check`: `cargo fmt --check`. `format` runs `cargo fmt`.
- `test`: `cargo test -p agent-runtime`, on the database in `AGENT_RUNTIME_DATABASE__URL` unless `DATABASE_URL` names another.

`#[sqlx::test]` creates a database per test, named `_sqlx_test_*`. Each test migrates it, starts the server on a socket in a temporary directory and calls it with the generated clients. The race tests start two runtimes on one test database and hold row, table or advisory locks from a test connection, so a call waits at a known point. One test runs the built binary to check that it serves a database one migration ahead and exits when its stdin closes.

```bash
DATABASE_URL=postgresql://zumi:zumi@127.0.0.1:5433/zumi cargo test -p agent-runtime
```
