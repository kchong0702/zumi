# Coding guidelines

These rules apply to all code in the channel service. For how the service is put together, read [the architecture overview](../architecture/overview.md).

## Follow the library's convention

Before you build a mechanism, check whether the standard library or a crate the service already uses has one: tokio and tokio-util, axum, reqwest, sse-stream, sqlx, figment, tracing, `keycloak-auth` or `telemetry`. If it does, use it the way its documentation shows. If none fits, look for a maintained crate before writing your own, and name the options you checked in the PR.

## Simplicity

- Keep it simple. Add a trait, layer or module only when the task needs it now.
- Write something that is used in only one place inline. Don't extract it into a variable, function or type.
- Make the smallest change that does the task.
- Remove modules, files and code that nothing uses anymore.

## Layout

- `src/main.rs` stays thin: it loads the config, starts telemetry, then runs the service. `src/lib.rs` only declares the modules. `src/router.rs` holds the routes and `src/server.rs` starts and stops the server.
- Each section of `config.toml` is a struct in its own file under `src/config/`. Put its checks on its fields with the `validator` derive, or give the field a type that can't hold a wrong value, such as `Url` or `NonZeroUsize`.
- A module with children is `name.rs` beside a `name/` folder, never `mod.rs`.
- Each module whose caller acts on its errors keeps them in its own `error.rs`, as a `thiserror` enum. Startup code (`main`, `server`, `config`) returns `anyhow::Result` and adds `context`, because its errors are only printed. An error implements `IntoResponse` only where it reaches HTTP.
- Define a type, function or helper above the code that uses it.
- Keep items private, or `pub(crate)`, unless another crate needs them.
- Take settings such as URLs, limits and timeouts from config. Never hardcode them.

## Types and errors

- Model the domain in types: `RunId`, `EventId`, `Source`, `RunStatus`, and one enum for each wire message. Store an enum as text with a `CHECK`.
- Parse outside data, such as a socket message, a token or an SSE event, at the boundary, and trust the type after that.
- Never `unwrap` or `expect` outside tests. Return the error, or log it where nothing can act on it.
- Convert numbers with `TryFrom` or `From`. Never cast with `as` where the value could be cut.
- Internal error text never reaches the app. Errors the app sees are an `ErrorCode` and a fixed message.
- Wait on a `CancellationToken` in anything that runs until the service stops, and track spawned tasks in a `TaskTracker`.

## Names

- A name says exactly what the thing is or does. Rename a misleading name.
- Follow Rust's naming: `snake_case` for functions and modules, `UpperCamelCase` for types, acronyms as words (`RunId`, `JwksUrl`).

## Comments

- Write no comments, doc comments included. If code needs one, rename or restructure it.
- Log with `tracing`, never `println!`.

## Tests

- The tests are in `tests/integration/`, laid out like `lib/keycloak-auth/tests`: `main.rs` lists the modules, each file tests one module, `common.rs` holds what they share, and data files go in `tests/fixtures/`. Logic that needs no server, file or database is tested in a `mod tests` at the end of its own file. `tests/config.rs` is a test crate of its own, because `figment::Jail` changes the environment and working folder of the whole process.
- Assert what a user of the code can observe: messages on the socket, requests the harness got and what Postgres recorded. Don't assert how it works inside.
- Write table-driven tests where cases differ only in their input.
- Never call the real Keycloak or harness. Use the fakes in `tests/integration/common/`.
- Tests that need Postgres use `#[sqlx::test(migrations = false)]` and call `Runs::migrate`, so the schema and `search_path` are tested too.

## Formatting and lint

`cargo fmt` formats the code. `cargo clippy --all-targets -- -D warnings`, with the workspace's `clippy::pedantic` lints, must report nothing. Fix a lint rather than allow it. Where a lint fires on a signature you don't own, use `#[expect(..., reason = "...")]` on the smallest item.

## Git

- Use Conventional Commits: `type(scope): summary`, with `feat`, `fix`, `refactor` or `chore`, and `channel-service` as the scope.
- Rebase onto the base branch. Never merge it in. Force-push only after a rebase, with `--force-with-lease`.
- Show evidence in the PR that the change works, and keep the PR small enough to review.
