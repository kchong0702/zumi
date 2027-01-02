# Coding guidelines

These rules apply to all code in the Zumi API. For how the service is put together, read [the architecture overview](../architecture/overview.md). The Rust rules are the same in the channel service, the Zumi API and the crates in `lib/`, so change [the channel service's copy](../../../channel-service/docs/development/coding-guidelines.md) in the same commit.

## Follow professional Rust projects

- Write the code the way established Rust services do. Our references are [matrix-authentication-service](https://github.com/element-hq/matrix-authentication-service), [crates.io](https://github.com/rust-lang/crates.io), [svix](https://github.com/svix/svix-webhooks) and [zero-to-production](https://github.com/LukeMathWalker/zero-to-production). When you are unsure, look at how two of them do it and name them in the PR. Never invent a style.
- Before you build a mechanism, check whether the standard library or a crate the service already uses has one: tokio and tokio-util, axum, reqwest, rmcp, sqlx, figment, tracing, `keycloak-auth` or `telemetry`. Use it the way its documentation shows. If none fits, look for a maintained crate before writing your own, and name the options you checked in the PR.

## Simplicity

- Write the plainest code that does the job. Add a trait, layer or module only when the task needs it now.
- Write something that is used in only one place inline, unless a separate function makes the code easier to read or test.
- Make the smallest change that does the task. Don't move, rename or remove anything the task didn't ask for.
- Remove modules, files and code that nothing uses anymore.
- Derive a trait, such as `Debug`, `Clone` or `FromRef`, instead of writing it by hand.

## Files

- `src/lib.rs` holds only `mod` and `pub use` lines, in the services and in the crates in `lib/`. Never put a type, function, constant or `impl` in it. A crate's main type has its own file, such as `telemetry.rs` for `Telemetry` and `keycloak.rs` for `Keycloak`.
- `src/main.rs` only starts things: it reads `.env`, loads the config, starts telemetry, runs the service and flushes telemetry. It is `#[tokio::main] async fn main() -> anyhow::Result<ExitCode>`, and no other function is `#[tokio::main]`. Add `clap` with the first command, not before.
- `src/router.rs` only lists routes and their layers.
- `src/server.rs` builds the state and the router, listens, serves and stops.
- A module with children is `name.rs` beside a `name/` folder. Never use `mod.rs`.
- Name a file after what it holds, such as `trace.rs` for traces.

## Modules

- Organise the service by domain and feature. A feature is one module, such as `history` or `auth`, that owns its routes, wire types, logic and errors, and exports a `router()` that `src/router.rs` merges. Don't group files by kind, such as `models/` or `utils/`.
- A feature's own file, such as `name.rs`, holds only `mod` and `pub use` lines. Its `name/` folder holds only the role files the feature needs:
  - `domain.rs`: the feature's types and their pure rules, such as which status changes are allowed. It never imports sqlx. A large domain splits by sub-concept under `domain/`.
  - `repository.rs`: the feature's SQL, in a `<Thing>Repository` that maps rows to domain types.
  - `service.rs`: a use case that does input and output.
  - `handlers.rs`: the feature's axum handlers and its `router()`.
  - `error.rs`: the feature's `thiserror` enum.
- Name repository methods generically: `find`, `find_all`, `find_by_<x>`, `insert`, `update` and `delete`. A fenced write is `update(&thing, expected_owner_or_version)`. Intent-named methods, such as `lease`, `finish` or `claim`, aren't repository methods: put the rule in the domain and the use case in the service.
- A `find` never writes, and an `update` saves the state the domain set. No SQL bakes in an intent, such as `SET ended_at = now()` or extending a session inside a find: the domain method changes the value, such as `grant.end(now)` or `session.extend(now, idle)`, and `update(&thing, expected)` saves it, fenced where a race is possible. Times are `time::OffsetDateTime`, except schedules, which use jiff for cron and time-zone maths.
- A `repository.rs` holds only repository structs and their impls; an enum's database text form is derived on the enum in its domain file with strum.
- Give an outside server that several features call a client in `src/clients/`: `clients.rs` holds only `mod` and `pub use` lines, beside `clients/<server>.rs` and `clients/<server>/error.rs`. A client that one feature uses stays in that feature, in a file named after the provider.
- A client in `src/clients/` never imports a feature; a type a client and a feature share lives in `src/domain/`.
- Put domain types that several features share in `src/domain/`: `domain.rs` holds only `mod` and `pub use` lines, beside one file per concept. It never imports axum, sqlx, reqwest or Tokio I/O.
- A domain file never imports clients, repositories or services.
- Keep shared setup that isn't a server flat in `src/`, such as `config`, `db`, `cli`, `router` and `server`.

## Inside a file

- Order a file as: `mod` lines, imports, `pub use`, constants, then types and functions. Group imports as the standard library, other crates, then `crate` and `super`, with a blank line between the groups.
- Define a type, function or helper above the code that uses it.
- Put a blank line between the logical steps of a function, and before its final value. Keep lines together only when they are one step.
- Keep items private, or `pub(crate)`, unless another crate needs them.

```rust
pub async fn serve(config: Config) -> anyhow::Result<()> {
    let address = SocketAddr::from((config.app.host, config.app.port.get()));

    let listener = TcpListener::bind(address)
        .await
        .with_context(|| format!("failed to listen on {address}"))?;

    info!(%address, "listening");

    axum::serve(listener, router())
        .with_graceful_shutdown(shutdown_signal()?)
        .await?;

    Ok(())
}
```

## Config

- Keep settings such as URLs, limits and timeouts in `config.toml`. Never hardcode them. `figment` loads the file, then environment variables over it.
- Start each variable with the service's full name, `ZUMI_API_`, and separate nested names with `__`, such as `ZUMI_API_APP__PORT`.
- Give each section of `config.toml` a struct in its own file under `src/config/`, with `#[serde(deny_unknown_fields)]`.
- End the name of the settings of another server the service calls with `Server`, such as `HarnessServer`, so it differs from the code that calls it.
- Check a value with the `validator` derive on its field, or with a type that can't hold a wrong value, such as `Url` or `NonZeroUsize`. Checks that sections share go in `src/config/validation.rs`.
- Name a function given to `validator` `validate_*`, such as `validate_positive`, and one given to serde's `deserialize_with` `deserialize_*`. Never name one like a sentence.
- Hold every secret in a `SecretString` from `secrecy`, and refuse one that is empty after `trim`. Call `expose_secret` only where the secret is sent.
- Keep secrets in the service's own `.env`, which git ignores, and list each in `.env.example`. Docker Compose reads the same `.env`.

## State

- Give the service one state struct and build it once. A handler takes only the part it needs with `State<...>`, through axum's `derive(FromRef)`.

## Errors

- Startup code (`main`, `server`, `config`) returns `anyhow::Result` and adds `context`, because its errors are only printed.
- Use a `thiserror` enum where the caller acts on the error. Keep it in the `error.rs` of the module it belongs to, never in one file for the whole service.
- Give a case the caller handles its own variant, such as `ExchangeError::InvalidToken`, instead of a method that inspects the error.
- Implement `IntoResponse` for an error only where it reaches HTTP.
- Internal error text never reaches the app. The app gets an `ErrorCode` and a fixed message.
- Never `unwrap` or `expect` outside tests. Return the error, or log it where nothing can act on it. The one exception is a fixed pattern in a `LazyLock<Regex>`.

## Types

- Model the domain in types: a newtype for an id, an enum for a set of states, one enum for each kind of wire message. Store an enum as text with a `CHECK`.
- Parse outside data, such as a request, a token or an event, at the boundary, and trust the type after that.
- Convert numbers with `TryFrom` or `From`. Never cast with `as` where the value could be cut.

## Names

- A name says exactly what the thing is or does, such as `with_audience` or `shutdown_signal`. Rename a misleading name.
- Follow Rust's naming: `snake_case` for functions and modules, `UpperCamelCase` for types, acronyms as words (`AgentRunId`, `JwksUrl`).

## Comments

- Write no comments, `///` doc comments included. If code needs one, rename or restructure it. The one exception is a doc comment on an MCP tool or a `JsonSchema` type, because the model reads it as the tool's description.

## Starting and stopping

- Serve with `axum::serve` and its `with_graceful_shutdown`. Limit every request with tower-http's `TimeoutLayer`, so a stuck one can't hold up the stop, and end a long stream when the service is asked to stop. After the requests, wait for background tasks, then flush traces.
- Wait on a `CancellationToken` in anything that runs until the service stops, and track spawned tasks in a `TaskTracker`.

## Logs and traces

- Log with `tracing`, never `println!`. Never log a token or a secret.
- Start logs, traces and metrics with the `telemetry` crate. Send `trace_headers()` on every call to another Zumi service, so one trace covers them all, and never to anyone else's service.

## Postgres

- Write queries in `src` with sqlx's `query!` macros, which check them against the schema when compiling. After you change a query or a table, run `pnpm exec nx run zumi-api:prepare` and commit `.sqlx/`.
- Create each migration with `cargo sqlx migrate add <name>`, never by hand. It makes a pair, up and down, named after the date and time. Add `-r` for a service's first migration, or it makes only the up file. Write the SQL in both files in place of the comment it puts there.
- Embed the migrations with `sqlx::migrate!`. `build.rs` is the one `sqlx migrate build-script` writes.
- Apply migrations with the service's `migrate` command, which its one-shot `zumi-api-migrate` container runs in Docker Compose. The server never migrates.

## Docker

- Build with `--locked`, so a stale `Cargo.lock` fails the build instead of changing silently.
- Cache dependencies with cargo-chef, and run on distroless as `nonroot`.

## Tests

- Write unit tests in `src`, in a `#[cfg(test)] mod tests` at the end of the file they test. A unit test needs no server, database or other service. Never put one in `tests/`.
- Write integration tests in `tests/integration/`: `main.rs` lists the modules, each file tests one module, `common.rs` holds what they share, and data files go in `tests/fixtures/`. `lib/keycloak-auth/tests` is the model.
- Give an integration test that changes the whole process, such as one that starts telemetry, a file of its own directly under `tests/`.
- Assert what a user of the code can observe. Don't assert how it works inside.
- Write table-driven tests where cases differ only in their input.
- Never call a real Keycloak, harness or other service. Use the fakes in `tests/integration/common`.
- Test against a real Postgres with `#[sqlx::test(migrations = false)]`, and apply the migrations with the service's own code, so the schema and `search_path` are tested too. Tests keep plain queries.

## Formatting and lint

`cargo fmt` formats the code. `cargo clippy --all-targets -- -D warnings`, with the workspace's `clippy::pedantic` lints, must report nothing. Fix a lint rather than allow it. Where a lint fires on a signature you don't own, use `#[expect(..., reason = "...")]` on the smallest item.

## Before you open a PR

Read your whole diff once against this page. These are the rules broken most often:

1. `lib.rs` holds only `mod` and `pub use` lines.
2. Every function has blank lines between its steps.
3. There are no comments.
4. Helpers sit above the code that uses them.
5. Nothing changed that the task didn't ask for.
6. The service's docs match the code.

## Git

- Use Conventional Commits: `type(scope): summary`, with `feat`, `fix`, `refactor` or `chore`, and `zumi-api` as the scope.
- Rebase onto the base branch. Never merge it in. Force-push only after a rebase, with `--force-with-lease`.
- Show evidence in the PR that the change works, and keep the PR small enough to review.
