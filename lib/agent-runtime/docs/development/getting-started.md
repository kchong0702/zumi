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

## The Python package

`uv sync --all-packages --all-groups` at the root builds the package into the root `.venv` with maturin, so `.venv/bin/agent-runtime` is the binary and `agent_runtime` imports from `python/`. uv builds it again when a file in its `cache-keys` changes: the crate's Rust code, protos, migrations, `.sqlx/`, `config.toml` and `pyproject.toml`, the `lib/telemetry` crate, and the root `Cargo.toml`, `Cargo.lock` and `rust-toolchain.toml`.

After you change a proto, run `pnpm exec nx run agent-runtime:proto` and commit `python/agent_runtime/generated/`. It runs `buf generate` with the plugins in `buf.gen.yaml`: `protoc`'s `python` and `pyi` from `grpcio-tools`, `grpc_python` through `scripts/protoc_gen_grpc_python.py`, and `mypy-protobuf`'s `mypy_grpc`. It then moves each package to `generated/<domain>/v1/` and points the stubs' `agent_runtime.<domain>.v1` imports at `agent_runtime.generated.<domain>.v1`, since `agent_runtime` is our own package. `check-generated` fails when they are stale.

`pnpm exec nx run agent-runtime:wheel` builds the wheel into `dist/agent-runtime/`.

## Checks

From the root, `pnpm exec nx run-many -t lint format:check typecheck test check-generated -p agent-runtime` runs:

- `lint`: `buf-lint` first, which runs `buf lint` with Buf's `STANDARD` rules, then `cargo clippy -p agent-runtime --all-targets -- -D warnings`, with the workspace's `clippy::pedantic` lints, then `ruff check`.
- `format:check`: `cargo fmt --check` and `ruff format --check`. `format` runs both formatters.
- `typecheck`: `pyright` on `python/`.
- `test`: `cargo test -p agent-runtime`, then `pytest`, on the database in `AGENT_RUNTIME_DATABASE__URL` unless `DATABASE_URL` names another.
- `check-generated`: runs `proto` and fails when `python/agent_runtime/generated/` changed.

`pnpm exec nx run agent-runtime:buf-breaking` runs `buf breaking` with the `FILE` rules against the protos on `main`, so it fails when a change renames, moves or renumbers a file, message or field.

`#[sqlx::test]` creates a database per test, named `_sqlx_test_*`. Each test migrates it, starts the server on a socket in a temporary directory and calls it with the generated clients. The race tests start two runtimes on one test database and hold row, table or advisory locks from a test connection, so a call waits at a known point. One test runs the built binary to check that it serves a database one migration ahead and exits when its stdin closes.

```bash
DATABASE_URL=postgresql://zumi:zumi@127.0.0.1:5433/zumi cargo test -p agent-runtime
```

The pytest tests start the built binary with `start_test_runtime` from `python/tests/conftest.py`, which migrates a new `agent_runtime_<uuid>` schema in the database and drops it afterwards. They run fake graphs only, never a model, and LangGraph's checkpointer conformance suite. Run them in `lib/agent-runtime`, where their pytest settings are:

```bash
cd lib/agent-runtime && DATABASE_URL=postgresql://zumi:zumi@127.0.0.1:5433/zumi uv run pytest
```
