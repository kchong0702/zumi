# Architecture

The app has two sides in one process group:

| Side                             | Does                                                                                                 |
| -------------------------------- | ---------------------------------------------------------------------------------------------------- |
| Rust, in `src-tauri/`            | Opens the window, signs the user in, keeps their session in the OS keychain and hands out app tokens |
| React, in `src/`, in the webview | Everything the user sees                                                                             |

The webview reaches the Rust side only through Tauri commands. `src-tauri/capabilities/default.json` lists what else it may use.

## Layout

```text
src/
  app/            the router, the providers and the shell around every page
  features/
    auth/         sign-in, sign-out and the guard on signed-in pages
    chat/         the chat page
    home/         the first page
    navigation/   the capabilities, their pins, the dialog that lists them and the command palette
  i18n/           every text the user reads, in locales/en.json
  shared/
    api/          the query client and the session
    components/   pieces more than one feature draws
    lib/          small helpers
    theme/        colours, fonts and the light or dark choice
src-tauri/
  src/
    auth/
      domain.rs   the access token and the authorization
      service.rs  signing in, renewing and signing out
      handlers.rs the commands: sign_in, cancel_sign_in, access_token and sign_out
      zumi_api.rs the session at the Zumi API
      keychain.rs the session token in the OS keychain
      error.rs    the errors, as codes for the webview
  capabilities/   what the webview may call
  tauri.conf.json the window, the bundle and the content security policy
tests/            Vitest tests, laid out as src/
```

A feature holds its own `api/`, `queries/`, `hooks/`, `components/`, `pages/` and `state/`, and other code imports it only through its `index.ts`.

## Sign-in

Sign-in follows [RFC 8252](https://datatracker.ietf.org/doc/html/rfc8252): the system browser, PKCE and a redirect to a port on 127.0.0.1.

```mermaid
sequenceDiagram
  participant W as Webview
  participant R as Rust side
  participant B as Browser
  participant K as Keycloak
  participant A as Zumi API
  W->>R: sign_in
  R->>R: listen on a free port, make the state and the PKCE verifier
  R->>B: open Keycloak's sign-in page
  B->>K: the user signs in
  K-->>B: redirect to 127.0.0.1 with the code and state
  B->>R: the callback
  R->>R: check the state
  R->>A: POST /api/auth/session with the code and verifier
  A-->>R: session token, app token
  R->>R: put the session token in the OS keychain
  R-->>W: app token and the seconds it lasts
```

- **The session token stays on the Rust side.** The keychain item is `com.zumi.desktop`, account `session`. The webview never gets it.
- **App tokens last minutes.** The webview keeps the current one in memory, in the `session` query of `src/shared/api/session.ts`, and asks `access_token` for the next one a minute before it ends. The Rust side gets it from `POST /api/auth/token`.
- **A refused session signs the user out.** When the Zumi API answers 401 for the session token, the Rust side deletes it and the webview shows the sign-in page. When the API can't be reached, the session stays and the page offers to try again.
- **Sign-out** calls `POST /api/auth/logout`, then deletes the keychain item. When the API can't be reached the user stays signed in and is told so, because the session would live on at the server. It doesn't sign the browser out of Keycloak, so signing in again may not ask for a password.
- **One sign-in at a time.** Starting another or pressing Cancel stops the one that waits. It gives up after five minutes.

`tauri-plugin-oauth` listens for the callback, `oauth2` makes the PKCE pair and the state, and `keyring` uses Keychain, Credential Manager or Secret Service.

## Navigation

`src/features/navigation/lib/capabilities.ts` lists the parts of Zumi that have a page, each with its category, path and icon. The rail, the All capabilities dialog, the ⌘K palette and the breadcrumb all read it, so a new page appears everywhere once it is in the list, `src/app/App.tsx` and the `capabilities` texts. Add one only when its page works.

The rail shows the pinned capabilities. Pins are kept on the device, in `localStorage` as `zumi:pins`. Only the page scrolls: the rail and the header stay in place, and no scrollbar shows.

## Configuration

`.env` holds the addresses. They are built into the app: Vite reads the `VITE_` ones, and `src-tauri/build.rs` passes on the ones the Rust side needs. Variables set in the environment win over `.env`, and without a `.env` the build uses `.env.example`.

| Variable            | Is                             |
| ------------------- | ------------------------------ |
| `VITE_ZUMI_API_URL` | The Zumi API's address         |
| `KEYCLOAK_URL`      | The realm the user signs in to |

## Theme

`src/shared/theme/tokens.css` names every colour, dark on `:root` and light on `:root[data-theme="light"]`. The choice is kept on the device in `localStorage` as `zumi:theme`, dark at first. `index.html` applies it before the first paint, and `useApplyTheme` also sets the window's title bar.

`src/shared/components/Backdrop.tsx` draws the three blurred shapes that drift behind a page's heading. They stand still when the system asks for reduced motion.
