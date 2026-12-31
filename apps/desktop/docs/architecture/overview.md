# Architecture

The app has two sides in one process group:

| Side                             | Does                                                                                                 |
| -------------------------------- | ---------------------------------------------------------------------------------------------------- |
| Rust, in `src-tauri/`            | Opens the window, signs the user in, keeps their session in the OS keychain and hands out app tokens |
| React, in `src/`, in the webview | Everything the user sees                                                                             |

The webview reaches the Rust side only through Tauri commands. `src-tauri/capabilities/default.json` lists what else it may use, and `src-tauri/src/lib.rs` adds the HTTP plugin for the Zumi API's address alone.

## Layout

```text
src/
  app/            the router, the providers and the shell around every page
  features/
    auth/         sign-in, sign-out and the guard on signed-in pages
    chat/         the chat page, the ask box, the socket and the run store
    home/         the first page
    navigation/   the capabilities, their pins, the dialog that lists them and the command palette
    research/     the research page: asking, plans that wait and research that runs
  i18n/           every text the user reads, in locales/en.json
  shared/
    api/          the query client, the session and requests to the Zumi API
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

## Chat

The app talks to two services. The Zumi API opens the user's general chat and holds its history. The channel service's `/ws` carries live runs: each message the user sends starts one run, whose id is the message's id.

```mermaid
flowchart LR
  page["ChatPage and AskBox"] --> hooks["hooks/useChat.ts"]
  hooks --> queries["queries/chat.ts: the thread and its history"]
  hooks --> store["state/chatStore.ts: live runs"]
  queries --> http["shared/api/http.ts, Tauri's HTTP plugin"]
  http --> api["Zumi API"]
  page --> connection["state/connection.ts: what to send"]
  connection --> store
  connection --> socket["api/socket.ts: sign-in and reconnecting"]
  socket --> channel["Channel service /ws"]
```

**Requests** to the Zumi API go through Tauri's HTTP plugin, because the API sends no CORS headers. A 401 makes the app ask for its session again, which signs the user out when the session has ended.

**The socket** opens once the user is signed in, on any page, and closes when they sign out.

```mermaid
sequenceDiagram
  participant A as App
  participant C as Channel service
  A->>C: auth with the app token
  C-->>A: ready
  A->>C: message {id, text, threadId, mode}
  C-->>A: events 1 to 7
  Note over A,C: the socket drops
  A->>A: show that it is reconnecting, wait, open it again
  A->>C: auth
  C-->>A: ready
  A->>C: resume {runId: id, lastEventId: 7}
  C-->>A: events 8 onwards
  Note over A,C: a minute before the token expires
  A->>C: auth with the next token
```

`partysocket` reopens a dropped socket, waiting 1 s and up to 10 s between tries. A close with 4401 means the token was refused, so the app gets a new one first. `tauri.conf.json` turns background throttling off, because macOS otherwise holds back the timers of a covered window and the token runs out.

**The run store** keeps every run of this session with the text and steps received so far.

- `applyEvent` turns one AG-UI event into the run's next state. Events it doesn't know change nothing but show that the run is going.
- Each run remembers its highest event id, and an event at or below it is dropped.
- A run is `sending` until its first event. When the socket is ready, each `sending` run is sent again under the same id and every other open run is resumed, so nothing is lost or run twice.
- `run_queued` puts a run in the queue, and its next event takes it out. While it is queued the user can edit it, delete it or send it now. The service doesn't confirm an edit, so the new text shows at once and is taken back when the answer is `not_queued`. `harness_error` on a run that is already going means only that the button's action failed: the run goes on, and its message says so.
- `run_resumed` drops text that never got its end.

**History** loads 50 messages at a time, older ones as the user scrolls up. `mergeEntries` puts a reply under its own message and shows a live run in place of its history. The app resumes, from its start, the run of every message on the newest page that has no reply, such as after a restart in the middle of one. While Chat is open the history reloads every 30 seconds, because what Zumi writes once background research ends isn't sent over the socket.

History holds only the content of messages, so an answer from an earlier session shows no steps, mode or agent name.

A reply is markdown. Links open in the browser, and a picture shows as a link, because the content security policy loads none from the internet. Known tools have a line under `chat.steps` in `en.json`, and any other tool shows as "Working on it".

## Research

The Research page asks a question in one of two depths. Both send it to the user's general chat, as the mode menu in Chat does:

- **Quick** sends it in `research` mode and opens Chat, where the answer arrives.
- **Deep** sends it in `deep_research` mode and stays on the page. Zumi hands it to the research agent, which writes a plan and waits. The report arrives in Chat.

```mermaid
sequenceDiagram
  participant A as App
  participant Z as Zumi API
  participant C as Channel service
  A->>C: message {mode: deep_research} on the general chat
  loop every 5 s while the page is open, and when a run changes
    A->>Z: GET /api/deep-research
    Z-->>A: what waits or runs, with its steps
  end
  A->>C: decide_plan {id, threadId, interruptId, decision: edit}
  C-->>A: events, until the changed plan waits
  A->>C: decide_plan {decision: start}
  C-->>A: events, until the report
```

**In progress** lists what `GET /api/deep-research` answers, so it is right after a restart, and the app keeps no copy. The agent plans in a run the app didn't start, whose events the socket doesn't carry, so the page asks for the list again every 5 seconds.

**A decision** (start, edit or discard) is a run in the run store, sent, sent again after a reconnect and followed like a message's run. It is on the research's own thread, and Chat shows only the runs of the general chat. A discarded plan leaves the list at once, and comes back if the discard fails. When a decision fails and the plan still waits, its row says so. When the research ended with it, such as after a model error, it leaves the list and the page says that it stopped. A decision names the plan it is on, so one made on an outdated list fails instead of starting a plan the user hasn't seen.

**Cancel** shows only once the research has started, because the channel service can stop only a run that came through it.

## Navigation

`src/features/navigation/lib/capabilities.ts` lists the parts of Zumi that have a page, each with its category, path and icon. The rail, the All capabilities dialog, the ⌘K palette and the breadcrumb all read it, so a new page appears everywhere once it is in the list, `src/app/App.tsx` and the `capabilities` texts. Add one only when its page works.

The rail shows the pinned capabilities. Pins are kept on the device, in `localStorage` as `zumi:pins`. Only the page scrolls: the rail and the header stay in place, and no scrollbar shows.

## Configuration

`.env` holds the addresses. They are built into the app: Vite reads the `VITE_` ones, and `src-tauri/build.rs` passes on the ones the Rust side needs. Variables set in the environment win over `.env`, and without a `.env` the build uses `.env.example`.

| Variable                   | Is                             |
| -------------------------- | ------------------------------ |
| `VITE_ZUMI_API_URL`        | The Zumi API's address         |
| `VITE_CHANNEL_SERVICE_URL` | The channel service's `/ws`    |
| `KEYCLOAK_URL`             | The realm the user signs in to |

## Theme

`src/shared/theme/tokens.css` names every colour, dark on `:root` and light on `:root[data-theme="light"]`. The choice is kept on the device in `localStorage` as `zumi:theme`, dark at first. `index.html` applies it before the first paint, and `useApplyTheme` also sets the window's title bar.

`src/shared/components/Backdrop.tsx` draws the three blurred shapes that drift behind a page's heading. They stand still when the system asks for reduced motion.
