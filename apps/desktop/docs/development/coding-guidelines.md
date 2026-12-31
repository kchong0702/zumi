# Coding guidelines

These rules apply to all code in the desktop app. For how it is put together, read [the architecture overview](../architecture/overview.md).

## Follow the library's convention

Before you build a mechanism, check whether Tauri, one of its plugins, TanStack Query, Zustand, React Router or another library the app uses already has one, and use it the way its documentation shows. If none fits, look for a maintained package before writing your own, and name the options you checked in the PR.

## Simplicity

- Keep it simple. Add an abstraction only when the task needs it now.
- Write something that is used in only one place inline.
- Make the smallest change that does the task.
- Remove files and code that nothing uses anymore.
- Write no comments and no file headers. If code needs one, rename or restructure it.

## React

- Lay a feature out as `api/`, `queries/`, `hooks/`, `components/`, `pages/`, `state/` and `lib/`, with an `index.ts` that only re-exports. Import another feature through its `index.ts`.
- Keep what comes from a server in TanStack Query and what lives in the app in Zustand. Write query and mutation options in `queries/`, and the hooks that use them in `hooks/`.
- Default-export a component from a file of its name. Define a helper above the code that uses it.
- Don't use `any` or the non-null `!`. Handle the missing case.
- Put every text the user reads in `src/i18n/locales/en.json`. Never show an internal name, such as a service or an agent's code name, or an error's raw text. Pick an error's message by its `code`, from `HttpError` or a command.
- Style with a CSS module beside the component, and take every colour and font from `tokens.css`.
- Call a Tauri command only from an `api/` folder.

## Rust

- `src/main.rs` stays thin. `src/lib.rs` declares the modules and builds the app.
- A module with children is `name.rs` beside a `name/` folder, never `mod.rs`.
- A module keeps its errors in its own `error.rs`, as a `thiserror` enum. A command's error reaches the webview as a code, and its detail goes to the log.
- Follow [the Rust rules of the services](../../../zumi-api/docs/development/coding-guidelines.md). Only `src/lib.rs` differs, because Tauri starts the app there.
- Never `unwrap` or `expect` outside tests.
- Never send the session token to the webview, and never log a token.
- Take the user through a page in the system browser with `authorization::Loopback`, which holds the PKCE, state and time limit. Never open an address from a server unless it is `https`.

## Tests

- Assert what a user of the code can observe, not how it works inside.
- Put TypeScript tests under `tests/`, laid out as `src/`, and Rust tests under `src-tauri/tests/`.
- Stand in for the Rust side with `mockIPC` from `@tauri-apps/api/mocks`, and for the channel service with a fake `WebSocket`.

## Formatting and lint

oxfmt and `cargo fmt` format the code. oxlint and `cargo clippy`, with the workspace's `clippy::pedantic` lints, must report nothing. Fix a lint rather than allow it.

## Git

- Use Conventional Commits: `type(scope): summary`, with `feat`, `fix`, `refactor` or `chore`, and `desktop` as the scope.
- Rebase onto the base branch. Never merge it in. Force-push only after a rebase, with `--force-with-lease`.
- Show the change in the PR with screenshots of the app, in dark and light.
