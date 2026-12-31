# Getting started

The app needs Node, pnpm and the Rust toolchain from the root README, and on Linux [Tauri's system libraries](https://v2.tauri.app/start/prerequisites/). Signing in needs Keycloak and the Zumi API, and chatting also needs the channel service and the harness. Read [the architecture overview](../architecture/overview.md) for how it is put together.

## Locally

1. From the repository root, run `pnpm run bootstrap` once. It copies `apps/desktop/.env.example` to `apps/desktop/.env`.
2. Start Keycloak and the Zumi API, as [the Zumi API's guide](../../../zumi-api/docs/development/getting-started.md) says. A local Keycloak keeps the realm it imported first: when sign-in fails with `invalid_scope`, [import the realm again](../../../../README.md#changing-the-realm).
3. To chat, start the harness and the channel service, as [the channel service's guide](../../../channel-service/docs/development/getting-started.md) says. The dev server's page comes from `http://localhost:1420`, so `apps/channel-service/.env` needs the `CHANNEL_SERVICE_WEBSOCKET__ALLOWED_ORIGINS` line of its `.env.example`. Without it the socket is refused with 403 and the app keeps reconnecting.
4. To connect an account in the marketplace, the Zumi API needs that provider's client. Without it the item says that it isn't set up.
5. Run `pnpm exec nx run desktop:dev`. It starts Vite on `http://localhost:1420` and opens the app. A change to the React code shows at once, and a change to the Rust code restarts the app.

On macOS the keychain asks again after each Rust rebuild, because an unsigned build counts as a new app. Choose Always Allow.

## Building

`pnpm exec nx run desktop:build` builds the release app with the addresses in `.env` and writes it to `target/release/bundle/`: an `.app` on macOS, an NSIS installer on Windows and an AppImage on Linux. The builds aren't signed yet.

The icons in `src-tauri/icons/` come from `pnpm exec tauri icon`.

## Checks

From the root, `pnpm exec nx run-many -t lint format:check typecheck test -p desktop` runs:

- `lint`: `oxlint`, then `cargo clippy -p desktop --all-targets -- -D warnings`.
- `format:check`: `oxfmt --check` and `cargo fmt --check`. `format` rewrites the files.
- `typecheck`: `tsc --noEmit`.
- `test`: `vitest run`, then `cargo test -p desktop`.

The tests need no browser, Keycloak or service.
