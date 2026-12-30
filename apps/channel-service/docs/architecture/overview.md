# Channel service architecture

Zumi's apps send messages and follow runs through the channel service. Each app holds one WebSocket to it. The service checks the app's Keycloak token, gets the user's settings from the Zumi API and starts runs with them on the Zumi harness with a token exchanged for the harness, carries the user's decisions on deep research plans and actions to it, tells the Zumi API about each tool the user always allows, and relays every AG-UI event of a user's runs to every socket that user has open. It also relays the replies Zumi starts on its own, such as when background research ends, which it hears of from NATS. Read this page before you change how the service is put together. Follow [the coding guidelines](../development/coding-guidelines.md) for the code itself, and [running the channel service](../development/getting-started.md) to start it.

```mermaid
flowchart LR
  app[Tauri app] -- "WebSocket /ws, Keycloak token" --> socket
  subgraph channel[channel service]
    socket[socket] --> users[Users: one hub per user]
    socket --> relays[Relays: one task per run]
    relays --> users
    started[StartedRuns: runs Zumi started on its own] --> relays
    socket -- "a socket opens" --> started
  end
  socket -- "JWKS, cached" --> keycloak[Keycloak realm zumi]
  relays -- "token exchange, aud zumi-harness; client credentials as zumi-channel" --> keycloak
  relays -- "RunAgentInput with the user's settings, SSE events" --> harness[Zumi harness]
  relays -- "GET /api/users/{userId}/settings, PUT /api/users/{userId}/always-allowed/{tool}, client-credentials token" --> api[Zumi API]
  harness -- "runs.started" --> nats[[NATS JetStream]]
  nats -- "every message to every process" --> started
  relays --> runs[(channel schema: agent_runs)]
```

## Modules

The crate is one Cargo package, `channel-service`, with a library and a thin binary.

| Module          | Holds                                                                                                                                                                                                                                                                                            |
| --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `main.rs`       | The binary: reads `.env`, loads the config, starts telemetry and runs `cli`                                                                                                                                                                                                                      |
| `cli`           | `Cli`: reads `migrate` or nothing from the arguments, then migrates or serves                                                                                                                                                                                                                    |
| `lib.rs`        | The module list, nothing else                                                                                                                                                                                                                                                                    |
| `server`        | Listens on `[app]`, serves the router and stops cleanly on SIGINT or SIGTERM                                                                                                                                                                                                                     |
| `router`        | The routes: `/health`, merged with `socket::router()` for `/ws`                                                                                                                                                                                                                                  |
| `config`        | `Config` and how it loads; each section of `config.toml` is a file in `config/`, with its own checks                                                                                                                                                                                             |
| `telemetry`     | The workspace crate for logs, traces and metrics                                                                                                                                                                                                                                                 |
| `clients`       | `clients::harness`: `Harness`, the client for the harness's AG-UI routes, and `Events`, which reads a run's server-sent events; `clients::zumi_api`: `ZumiApi`, the client for the Zumi API's settings and always-allowed routes                                                                 |
| `domain`        | The types several modules share: `EventId`, `HarnessEvent` and its `parse`, `Input`, `Mode`, `PlanDecision`, `ToolName`, `RunAction` and the user's `Settings`; `AgentRun`, with the rules for leasing, recording progress and finishing it; `AgentRunId`, `AgentRunSource` and `AgentRunStatus` |
| `db`            | `connect`, the pool on the `channel` schema, and `migrate`, which creates the schema and applies the embedded migrations                                                                                                                                                                         |
| `agent_runs`    | `AgentRunRepository`: the `agent_runs` queries                                                                                                                                                                                                                                                   |
| `users`         | `Users`: per user, a broadcast channel to every socket, the sockets' tokens and a signal when the last closes                                                                                                                                                                                    |
| `relay`         | `Relays`, the controller that starts, replaces and stops one relay task per run                                                                                                                                                                                                                  |
| `started_runs`  | `StartedRuns`, which reads `runs.started` from NATS and has `Relays` follow each run while its user has a socket open                                                                                                                                                                            |
| `socket`        | The `/ws` handler and its `router()`, the socket loop, and the `ClientMessage`, `ServerMessage` and `ErrorCode` wire types                                                                                                                                                                       |
| `keycloak-auth` | The workspace crate that checks app tokens and exchanges them for the harness                                                                                                                                                                                                                    |

`Relays` doesn't depend on a socket. A relay of an app run stops when the user's last socket closes; a relay of another `AgentRunSource`, such as WhatsApp, runs until its run ends or the service stops. Every relay still exchanges the freshest token of the user's open sockets, so a later source also brings its own way to get a harness token.

## Libraries

| Need                     | Library                                                | Also considered                                                                                                                        |
| ------------------------ | ------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------- |
| HTTP and sockets         | `axum` 0.8 with `ws`                                   | `tokio-tungstenite` alone, which leaves routing, extractors and the upgrade to us                                                      |
| Token check              | `keycloak-auth` (on `axum-keycloak-auth`)              | Already the workspace's crate for this                                                                                                 |
| HTTP client              | `reqwest` 0.12                                         | The version `keycloak-auth` takes, so one client serves Keycloak and the harness                                                       |
| SSE                      | `sse-stream`                                           | `eventsource-stream`, last released in 2023; `reqwest-eventsource`, which retries on its own                                           |
| Reconnect backoff        | Computed in `relay`, jitter from `fastrand`            | `backoff` (unmaintained), `backon` (jitter only adds), `exponential-backoff` (clamps its jitter)                                       |
| NATS                     | `async-nats` 0.53 with `jetstream`, `nkeys` and `ring` | The `nats` crate, which NATS deprecated for `async-nats`; NATS's plain subscriptions, which keep no message for a process that is down |
| Postgres                 | `sqlx` 0.9, queries checked by the compiler            | `tokio-postgres`, which has no pool or migrations; `diesel`, whose async support is a separate crate                                   |
| Migrations               | `sqlx::migrate!`, reversible, embedded                 | `refinery`, which has no down migrations                                                                                               |
| Commands                 | `clap`                                                 | Reading `std::env::args` by hand                                                                                                       |
| Config                   | `figment` with `dotenvy`, checked with `validator`     | `config`, which can't refuse unknown keys; `envy` with `toml`, two passes and no merge                                                 |
| Tasks                    | `tokio-util` `TaskTracker`, `CancellationToken`        | A `JoinSet`, which owns its tasks and can't be shared behind `Arc`                                                                     |
| Logs, traces and metrics | `telemetry` (on `tracing` and OpenTelemetry)           | Already the workspace's crate for this                                                                                                 |

## Tokens

`keycloak-auth` checks every app token locally: the RS256 signature against the realm's keys, discovered at `[auth] url`, the issuer `<public_url>/realms/<realm>`, that `aud` names `zumi-channel` (`[auth] client_id`), `exp` and `nbf`, that `typ` is `Bearer`, so an ID token is refused, and that `sub` is a UUID, the user's Keycloak id. It keeps the keys and fetches them again when a token names a key ID it doesn't know. It allows 60 s of clock skew, the library's default. The skew applies only to this check: an open socket still closes at its token's `exp`, which `User::expires_at` carries.

Before each call to the harness, the relay exchanges the user's app token with `Keycloak::exchange`. It authenticates as `zumi-channel` with `[auth] client_secret` in the form body and sends `grant_type=urn:ietf:params:oauth:grant-type:token-exchange`, the app token as `subject_token`, `subject_token_type=urn:ietf:params:oauth:token-type:access_token` and `audience=zumi-harness` (`[harness] audience`). The exchanged token expires with the app token, so the service exchanges again for every connect, reconnect and cancel, with the freshest app token among the user's open sockets.

The Zumi API's settings and always-allowed routes take the service's own token instead, since they are about a user but not called as one. The client gets it from `keycloak-auth`'s `Keycloak::client_token`, which asks Keycloak's token endpoint for one with `grant_type=client_credentials`, as `zumi-channel` with `[auth] client_secret` in the form body, and keeps it until 30 seconds before it expires. The realm gives `zumi-channel` the `zumi-api-audience` scope, so the token's `aud` names `zumi-api`, and the Zumi API lets only the `zumi-channel` service account call those routes. The call gets `[zumi_api] timeout` (5 s); the token request has the HTTP client's own timeouts, like the token exchange.

## The socket

`GET /ws` upgrades to a WebSocket.

- **Auth.** The app sends `Authorization: Bearer <token>` on the upgrade. A token that fails the check gets 401 before the upgrade. Without the header, the first message must be `{"type":"auth","token":...}` within `[websocket] auth_timeout` (10 s), or the service closes the socket with code 4401. At most `[websocket] max_unauthenticated` (64) sockets may wait for their auth message at once; past that, a request without the header gets 503 before the upgrade.
- **Origin.** A request whose `Origin` matches none of `[websocket] allowed_origins` (such as `tauri://localhost`) and isn't the service's own host gets 403. A request with no `Origin` is allowed.
- **Ready.** Once authenticated, the service sends `{"type":"ready"}`.
- **Expiry.** The service closes the socket with 4401 at its token's `exp`, with no leeway. The app sends `{"type":"auth","token":...}` with a refreshed token before then, which moves the close to the new token's `exp`. A refreshed token that fails the check, or names another user, closes the socket with 4401.
- **Keepalive.** The service pings every `[websocket] ping_interval`. A ping or message that fails or takes longer than `[websocket] write_timeout` closes the socket. A socket that falls more than `[websocket] send_buffer` events behind, rounded up to a power of two by Tokio's broadcast channel, is closed with 1008. A message from the app larger than `[websocket] max_message_bytes` (32 KiB) closes the socket.

From the app:

| Message                                                                                                 | Does                                                                                                                                                                                                                    |
| ------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `{"type":"message","id":<uuid>,"content","threadId":<uuid>,"mode","openNote","timezone","interruptId"}` | Starts a run on the thread `threadId` with `runId` = `id`. See [a message's content](#a-messages-content), [a message's thread and mode](#a-messages-thread-and-mode) and [reusing a message id](#reusing-a-message-id) |
| `{"type":"decide_plan","id":<uuid>,"threadId":<uuid>,"interruptId","decision"}`                         | Answers the deep research plan that waits on the thread, as a run with `runId` = `id`. See [deciding on a plan](#deciding-on-a-plan)                                                                                    |
| `{"type":"decide_approval","id":<uuid>,"threadId":<uuid>,"interruptId","decision"}`                     | Answers an action that waits for the user on the thread, as a run with `runId` = `id`. See [answering an action](#answering-an-action)                                                                                  |
| `{"type":"resume","runId","lastEventId"}`                                                               | Relays the run's events after `lastEventId` again, replacing any relay of that run                                                                                                                                      |
| `{"type":"cancel","runId"}`                                                                             | Asks the harness to cancel the run; its terminal event then arrives as usual                                                                                                                                            |
| `{"type":"edit","runId","content"}`                                                                     | Asks the harness to replace the content of the user's run queued behind another                                                                                                                                         |
| `{"type":"delete","runId"}`                                                                             | Asks the harness to delete the user's queued run, which then ends as cancelled                                                                                                                                          |
| `{"type":"send_now","runId"}`                                                                           | Asks the harness to run the user's queued run next, cancelling the run it waits behind                                                                                                                                  |
| `{"type":"auth","token"}`                                                                               | Replaces the socket's token                                                                                                                                                                                             |

To the app:

| Message                                                                | When                                                                                                                                                                                                                                                                 |
| ---------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `{"type":"ready"}`                                                     | The socket is authenticated                                                                                                                                                                                                                                          |
| `{"type":"event","runId","eventId","event":{...}}`                     | Every AG-UI event of the user's runs, exactly as the harness sent it; `eventId` is the harness's id, left out for an event the harness sends without one. `RUN_STARTED` carries the run's `threadId`, which is how the app knows the thread of a run it didn't start |
| `{"type":"status","runId","state":"reconnecting","attempt","retryAt"}` | The harness stream dropped; the next try is at `retryAt`                                                                                                                                                                                                             |
| `{"type":"status","runId","state":"reconnected"}`                      | The stream is back after one or more `reconnecting`                                                                                                                                                                                                                  |
| `{"type":"error","runId","code","message"}`                            | A message was invalid, or the harness or Keycloak refused the request                                                                                                                                                                                                |

Error codes are `bad_request`, `unauthorized`, `not_found`, `run_in_progress` (the harness's 409 for a message, such as an id another thread's run has), `daily_limit_reached` (the harness's 402: the user's spend today reached their daily limit, so no run starts), `research_off` (the harness's 409 with `detail.code` `research_off`: the run needs research, which the user switched off), `not_queued` (the harness's 409 for an `edit`, `delete` or `send_now`: the run left the queue), `run_ended`, `harness_error` (also when the Zumi API refuses the user's settings for a new run with a 4xx) and `internal`. A run or thread that isn't the user's is `not_found`. The `message` is the harness's own message when it refused the request with one, its `detail` text or `detail.message`, which for `daily_limit_reached` and `research_off` is the text to show the user, the name of its HTTP status when it refused without one (such as `Not Found`), a fixed text per code otherwise, or for `bad_request` what was wrong with the app's message. An `error` for a message that couldn't be parsed has no `runId`. Internal error text never reaches the app.

A message the harness gets while another run holds its thread waits queued in the harness, which streams it as usual: its events start with `RUN_STARTED` and the `CUSTOM` event `run_queued`, and the rest follow once it runs, or once it steers into the running run, which ends it. The service doesn't choose between queueing and steering: it sends the user's `followUp` with every run (see [relaying a run](#relaying-a-run)), and the harness decides from it.

The service handles a `cancel`, `edit`, `delete` or `send_now` in its own task, so the socket keeps answering pings, and gives the token exchange and the harness call `[harness] cancel_timeout` (10 s).

Every socket of a user gets every event of that user's runs, within one process. The app keeps the highest `eventId` it has per run, drops events at or below it, and sends that id in `resume`. An event with no `eventId` is always applied: the harness's `RUN_STARTED`, `run_queued` and terminal event, which the harness sends without an SSE `id:` because they aren't stored events to resume from, and an event the channel service makes itself, such as the give-up `RUN_ERROR`.

### A message's content

A message's `content`, and an `edit`'s, is a list of AG-UI 1.0 content parts, in camelCase, which the harness gets unchanged as the user message's `content`:

```json
[
  { "type": "text", "text": "What's in this picture?" },
  {
    "type": "image",
    "source": {
      "type": "file",
      "value": "<sha256>",
      "provider": "zumi",
      "mimeType": "image/png"
    },
    "metadata": { "filename": "cat.png" }
  },
  {
    "type": "document",
    "source": {
      "type": "file",
      "value": "<sha256>",
      "provider": "zumi",
      "mimeType": "application/pdf"
    },
    "metadata": { "filename": "paper.pdf" }
  }
]
```

A part is `text`, `image`, `audio`, `video` or `document`. A picture is an `image`; any other file the user uploaded is a `document`. A file's `source` is always a `file` the Zumi API holds: `value` is the lowercase hex SHA-256 its `POST /api/uploads` answered, `provider` is `zumi`, and `metadata.filename` is the file's name. The service answers `bad_request` to an empty list, a text part with no text, an unknown part type, a source other than `file`, a `value` that isn't a SHA-256, a `provider` other than `zumi`, and for now to an `audio` or `video` part.

### A message's thread and mode

- **`threadId`**, required, is one of the user's threads. The app opens and lists threads through the Zumi API's `/api/threads`. The harness checks the thread, so another user's thread is `not_found`.
- **`mode`** is `normal` (the default), `research` or `deep_research`. The harness gets it in `forwardedProps`. It counts only in the general chat.
- **`openNote`**, optional, is the path of the note the user has open beside a subject's chat, such as `Kubernetes/Pods.md`. The harness gets it in `forwardedProps` as `open_note`. It counts only in a subject's chat.
- **`timezone`**, optional, is the IANA name of the timezone the user is in, such as `Europe/Paris`. The harness gets it in `forwardedProps`. It tells Zumi the user's time when they schedule a job.
- **`interruptId`**, optional, is the action that waits for the user and that the app shows them as they send the message. The harness gets it in `forwardedProps` as `approval`. A plain yes then allows the action, and any other message turns it down.

The thread, the mode, the open note and the timezone aren't recorded: only posting the run needs them.

### Deciding on a plan

Deep research writes a plan and waits for the user. The app gets the waiting plan from the Zumi API's `GET /api/deep-research` and sends the user's decision with its `threadId` and `interruptId`. The service resumes the thread with it, as a new run with LangChain's decision as the payload of AG-UI's `resume`:

| `decision`                        | Payload                                 | Then                                                                                                                                |
| --------------------------------- | --------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `{"type":"start"}`                | `{"type":"approve"}`                    | The research runs, and its events end with the report                                                                               |
| `{"type":"edit","change":<text>}` | `{"type":"respond","message":<change>}` | The research agent plans again with the change, and the run ends with `RUN_FINISHED` and an `interrupt` outcome: the new plan waits |
| `{"type":"discard"}`              | `{"type":"reject"}`                     | The run ends without any research                                                                                                   |

The run is relayed, recorded, resumed, cancelled and refused like a message's run, and its id is reused in the same way. A decision on a thread where no plan waits ends with `RUN_ERROR` and code `invalid_resume`. At the user's daily limit `start` and `edit` stream the limit's text and end with `RUN_FINISHED`, `result` `{"refused":"daily_limit"}` and the same `interrupt` outcome: the plan still waits.

### Answering an action

Zumi stops before it does something that matters, such as sending an email, and waits for the user. The app gets the waiting action from the Zumi API's `GET /api/approvals` and sends the user's answer with its `threadId` and its `id` as `interruptId`. The service resumes the thread with it, as with a plan:

| `decision`                       | Payload                            | Then                                                         |
| -------------------------------- | ---------------------------------- | ------------------------------------------------------------ |
| `{"type":"allow"}`               | `{"type":"approve"}`               | The action runs                                              |
| `{"type":"always_allow","tool"}` | `{"type":"approve","always":true}` | The action runs, and later ones of its kind no longer ask    |
| `{"type":"edit","args":{...}}`   | `{"type":"edit","args":{...}}`     | The action runs with these arguments instead                 |
| `{"type":"deny"}`                | `{"type":"reject"}`                | The action doesn't run, and Zumi hears that the user said no |

When the account's provider, such as Google, asks the user its own questions about a call, the card carries them as `requests`, and the app answers with `edit` and `args` keyed by each request's key, each value the answers to that request's form, or `deny`.

An answer to an action that no longer waits is `run_in_progress`, the harness's 409, with the harness's message.

`always_allow` names the action's tool, such as `gmail_send_message`, which the app reads from the action's card; a name with anything but letters, digits, `_` and `-` is `bad_request`. Once the harness has accepted the answer, the service adds the tool to the user's always-allowed tools with the Zumi API's `PUT /api/users/{userId}/always-allowed/{tool}`, in a task of its own, so the run's events don't wait for it. Adding a tool the user already allows changes nothing. When the harness refuses the answer nothing is added, and when the Zumi API fails the service logs it and the answer still stands.

```mermaid
sequenceDiagram
  participant A as app
  participant C as channel service
  participant K as Keycloak
  participant Z as Zumi API
  participant H as harness
  A->>C: decide_approval {id, threadId, interruptId, decision always_allow, tool}
  C->>K: client credentials as zumi-channel, unless its token is kept
  C->>Z: GET /api/users/{userId}/settings
  C->>H: POST /runs, resume payload {type approve, always true}, forwardedProps the settings
  alt the harness refuses
    H-->>C: 409
    C-->>A: error run_in_progress, nothing added
  else the harness accepts
    H-->>C: SSE events
    C-->>A: events
    C->>K: client credentials as zumi-channel, unless its token is kept
    C->>Z: PUT /api/users/{userId}/always-allowed/{tool}
    Note over C,Z: a failure is logged, the answer stands
  end
```

### Reusing a message id

A reused id follows its recorded run, whatever `threadId` and `mode` the message names.

| The `id` is                                | The service                                                                    |
| ------------------------------------------ | ------------------------------------------------------------------------------ |
| New                                        | Posts the run to the harness                                                   |
| Another user's recorded run                | Answers `not_found`, as for a run that doesn't exist                           |
| The user's recorded run, still `running`   | Relays its events from the start (`Last-Event-ID` 0), without posting it again |
| The user's recorded run that ended         | Answers `run_ended`: the app sends a new message with a new id                 |
| A run already being relayed in the process | Does nothing more: every socket of the user already gets its events            |

## Relaying a run

`Relays` keeps one relay task per run in the process, in a map from `AgentRunId` to the task's cancel token and a generation number, so a replaced relay never removes its successor's entry. A relay runs until the run's terminal event (`RUN_FINISHED` or `RUN_ERROR`), until its cancel token fires, or until the service stops. An app run's token fires when the user's last socket closes: the relay closes its harness stream, and the harness keeps running the run. When the app comes back it sends `resume` with its last `eventId`, and a new relay asks the harness for the events after it.

To connect, a relay exchanges the user's freshest token, then either posts the run or asks for its events (`GET /runs/<id>/events` with `Last-Event-ID`). To post it, the relay first gets the user's settings from the Zumi API's `GET /api/users/{userId}/settings`, then sends `POST /runs` with the `RunAgentInput`: `threadId` is the message's, `messages` holds the one user message, `forwardedProps` is `{"mode", "open_note", "timezone", "approval"}` with the settings beside them, `approvals`, `followUp`, `capabilitiesOff`, `alwaysAllowedTools` and `dailyLimit`, as the Zumi API puts them in the runs it starts, and `state`, `tools` and `context` are empty; for a decision on a plan or an action `messages` is empty, `resume` holds the decision and `forwardedProps` holds only the settings. So the harness never asks for them. When the Zumi API refuses the settings with a 4xx, the relay starts no run and sends `error` `harness_error`; the app can send the message again. When Keycloak or the Zumi API fails with a 5xx or times out, the relay tries again as it does after a harness 5xx, with `status` `reconnecting`, until `give_up_after`. A run is recorded only after the harness accepts it, and is recorded even when the app leaves right after. A relay forwards only events whose id is above the last one it relayed, and skips the rest. An event without an id, the harness's `RUN_STARTED`, `run_queued` and terminal event, is always forwarded and leaves the last id as it was, so `last_event_id` only ever holds an id the harness sent.

The harness stream drops when it ends without a terminal event, fails, or stays silent for `[harness] idle_timeout` (45 s; the harness pings every 15 s). The relay then reconnects with backoff: `[relay] reconnect_initial` (1 s), doubling up to `[relay] reconnect_max` (30 s), each wait ±20 % at random. It sends the app `reconnecting` before each wait and `reconnected` each time it connects again. Only a new event, one with an id above the last relayed, restarts the backoff, the attempt count and the give-up clock, so a stream that connects but brings nothing new still counts toward giving up. When the relay has gone `[relay] give_up_after` (10 min) without a new event since the stream first dropped, it records the run as `error`, sends the app a `RUN_ERROR` event with code `timeout` and the message "The assistant stopped responding. Send your message again.", and asks the harness to cancel the run.

A refusal from the harness (a 4xx other than 408 and 429) isn't retried: the relay sends an `error` and stops. A 4xx from Keycloak's token exchange is retried, since the app may be refreshing its token, and the relay stops anyway when the user's last socket closes. An event the relay can't read, one with an id that isn't a number, with data that isn't JSON, or larger than `[harness] max_event_bytes`, ends the run as with giving up, except that the `RUN_ERROR` code is `malformed_event` and the message "The assistant sent a reply that could not be read. Send your message again.". Retrying would read the same event again.

```mermaid
sequenceDiagram
  participant A as app
  participant C as channel service
  participant K as Keycloak
  participant H as harness
  participant Z as Zumi API
  A->>C: message {id, content, threadId, mode}
  C->>K: exchange the app token (audience zumi-harness)
  C->>K: client credentials as zumi-channel, unless its token is kept
  C->>Z: GET /api/users/{userId}/settings
  alt the Zumi API refuses with a 4xx
    C-->>A: error harness_error, no run
  else Keycloak or the Zumi API fails for now
    C-->>A: status reconnecting, then tries again
  end
  Z-->>C: approvals, followUp, capabilitiesOff, alwaysAllowedTools, dailyLimit
  C->>H: POST /runs (runId = id, threadId, forwardedProps.mode and the settings)
  Note over C,H: another user's thread is 404, which the app gets as error not_found
  H-->>C: SSE RUN_STARTED without an id, events 101, 102
  C-->>A: RUN_STARTED, events 101, 102, to every socket of the user
  Note over C,H: the stream drops
  C-->>A: status reconnecting, attempt 1, retryAt
  C->>K: exchange again
  C->>H: GET /runs/{id}/events, Last-Event-ID 102
  H-->>C: SSE events 103 onwards, then RUN_FINISHED without an id
  C-->>A: status reconnected, then events 103 onwards and RUN_FINISHED
  Note over A,C: the app leaves: the relay stops, the run goes on at the harness
  A->>C: resume {runId, lastEventId}
  C->>H: GET /runs/{id}/events, Last-Event-ID
```

## Runs Zumi starts on its own

When a background job ends, the harness starts a run on Zumi's thread to tell the user, so no app asked for that run's events. The harness announces it on the NATS subject `runs.started` as `{"runId","userId"}`, whose schema is `lib/nats/runs.started.schema.json`, and `StartedRuns` follows it with an ordinary relay of an `app` run: `GET /runs/<runId>/events` from the first event, with the user's own exchanged token, to every socket of the user.

- **Every process reads every message.** Each one makes an ordered consumer of its own on the stream `[nats] runs_started_stream`, which starts at the oldest message the stream keeps. JetStream drops the consumer when the process goes away, and `async-nats` makes it again after a disconnect and goes on after the last message it read.
- **No socket open.** The process keeps each run's id, user and expiry in memory, and follows the user's kept runs each time one of their sockets opens. So a reply that starts while the app is closed, or while the service restarts, still arrives live. An app that leaves before the run ends gets it again from its first event when it comes back, and drops the events it has.
- **Runs that ended.** Before it follows a run, the service looks it up in `agent_runs`, and forgets it when it ended. It also forgets a run once its message is older than the stream keeps, 24 hours, which it reads from the stream's own settings. A run that ended while no process relayed it has no recorded end, so the app gets all of its events at once, up to `RUN_FINISHED`.
- **Duplicates.** A message may arrive more than once. A run that is kept isn't kept twice, one that is being relayed isn't relayed again, and one that ended is in `agent_runs`.
- **Failures.** The harness creates the stream. While NATS can't be reached or the stream isn't there yet, the service logs it, tries again every `[nats] retry_every` (5 s) and serves its sockets as usual. A message that can't be read is logged and skipped. Without a `[nats] url` the service reads nothing.

Two processes that both hold a socket of the user both follow the run, each for its own sockets, and the first to lease it in `agent_runs` keeps its row. An app that opens in the middle of such a reply, while the process already relays it, shows it once it has ended, from the history. Only the harness may publish to `runs.started`, because the service takes the `userId` as it is. The harness still checks the run against that user's own token, so a wrong `userId` never shows a user someone else's run. Sending these replies to WhatsApp comes with WhatsApp (#25).

```mermaid
sequenceDiagram
  participant H as harness
  participant N as NATS JetStream
  participant C as channel service
  participant P as Postgres
  participant A as app
  H->>N: runs.started {runId, userId}
  N->>C: to every process
  C->>C: keep the run for as long as the stream does
  alt the user has a socket open here
    C->>P: did the run end?
    C->>H: GET /runs/{runId}/events, Last-Event-ID 0
    H-->>C: RUN_STARTED {threadId} to RUN_FINISHED
    C->>P: record the run's end
    C-->>A: every event, to every socket of the user
  else the app is closed
    A->>C: opens a socket
    C->>P: did the run end?
    C->>H: GET /runs/{runId}/events, Last-Event-ID 0
    H-->>C: events
    C-->>A: events
  end
```

## What Postgres keeps

The service's tables live in the `channel` schema (`[database] schema_name`), created by the migrations embedded from `migrations/`. Every connection sets `search_path` to the schema, so the queries name tables without it, and sqlx keeps its versions in `channel._sqlx_migrations`.

| Column                                   | Holds                                                                                                                                                                                                              |
| ---------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `id`                                     | The run's id, the same at the harness                                                                                                                                                                              |
| `user_id`                                | The user's Keycloak id                                                                                                                                                                                             |
| `source`                                 | `app` or `whatsapp`                                                                                                                                                                                                |
| `channel_id`                             | Empty exactly when `source` is `app`, which a `CHECK` enforces                                                                                                                                                     |
| `status`                                 | A `AgentRunStatus` as text, with a `CHECK`: `running`, then `finished` (`RUN_FINISHED`), `cancelled` (`RUN_FINISHED` whose `outcome.type` is `cancelled`) or `error` (`RUN_ERROR`, giving up or a malformed event) |
| `last_event_id`                          | The highest event id relayed, at most `[relay] persist_interval` behind while the run is relayed; an event without an id leaves it                                                                                 |
| `owner`, `heartbeat_at`                  | The process relaying the run, and when it last leased or recorded the run                                                                                                                                          |
| `created_at`, `active_at`, `finished_at` | When the run was recorded, last relayed an event, and ended                                                                                                                                                        |

`agent_runs` is indexed, for running runs, on `heartbeat_at`, for the lease sweeper that comes with WhatsApp (#25). Each process picks a random `owner` id when it starts. A relay records a new run with its owner. A relay that follows an existing run leases it first by setting `owner` and `heartbeat_at`, fenced on the owner it read, adding the row when there is none, as for a run Zumi started on its own, so of two processes that lease a run at once only one wins. Every later write is fenced with `AND owner = <its own id>` and reports whether it changed the row: when another process has taken the run over, even while the write waited on its row lock, the write changes nothing. A relay of an `app` run that lost the lease or a write goes on, because its process still holds sockets of the user, and leaves the row to the other process. Any other relay stops without sending the event, so a message to WhatsApp goes out once. A write to a row that doesn't exist, because recording the run failed, counts as held. When the lease itself fails, the relay sends `internal` and stops, and the app can `resume`. A run ends once: `AgentRun::finish` refuses a run that isn't `running`, and the relay logs it and goes on. `heartbeat_at` moves only when the relay leases the run or writes progress, so a run waiting quietly on a long tool call looks idle; the sweeper (#25) has to allow for that.

A relay writes `last_event_id` at most once every `[relay] persist_interval` (1 s), and once more when it stops, and moves `active_at` only when `last_event_id` advances or the run ends. It records the run's end, with its status and the terminal event's id, before it sends that event, so an app that closes its socket on `RUN_FINISHED` can't cut the write short. A failed write is logged and the relay goes on, since `resume` uses the app's own `lastEventId`.

A run whose end no relay sees, because the app left before it ended and never resumed it, stays `running`. The lease sweeper (#25) will reconcile such runs with the harness.

## Observability

The `telemetry` crate sends logs to stderr as JSON (`[observability] log_format = "json"`) or text, filtered by `log_level`. With `tracing_enabled`, spans at `trace_level` and above go over OTLP HTTP to `otlp_endpoint`, which is the collector in Docker, tagged with the service name, version and environment. With `metrics_enabled`, how long each HTTP request took and how large it was go there too. Every request except `/ws` has a span, since that one would last as long as the socket. A request with a W3C `traceparent` header joins the caller's trace. Each relay is a `relay run` span, and cancelling, editing, deleting or sending a run now is a `run action` span. Every call to the harness carries that span's `traceparent`, so a run and everything it calls are in the trace of the message that sent it. A run followed as its `runs.started` message arrives has a `run started` span, which starts a trace of its own.

## Stopping

On SIGINT or SIGTERM the service stops accepting connections and waits for open requests to finish. `[app] request_timeout` limits every request, and one that takes longer gets a 408, so a stuck request can't hold up the stop. A client that never finishes sending its headers, or stops reading its answer, still can, until Docker kills the container. Next the service cancels the shared shutdown token, which closes every socket with 1001, including those still waiting for their auth message, and stops the NATS reader and every relay, then waits up to `shutdown_timeout` for the relays to finish their last writes and cancels any that haven't. `Relays` refuses new relays once shutdown has begun. The harness keeps running the runs. The traces go out last, so they include whatever was cancelled. Docker kills a container 10 seconds after asking it to stop, so `docker-compose.yaml` sets `stop_grace_period` to 30 seconds. Raise it together with `request_timeout` and `shutdown_timeout`.

## Settings

`config.toml` holds every URL, limit and timeout. Environment variables with the `CHANNEL_SERVICE_` prefix override it, and `__` separates the section from the key, such as `CHANNEL_SERVICE_APP__PORT` or `CHANNEL_SERVICE_DATABASE__URL`. `main.rs` first reads the `.env` in the folder it runs from into the environment with `dotenvy`, which never overrides a variable already set. Secrets live only in `.env`, which git ignores; `.env.example` lists them. It also sets `CHANNEL_SERVICE_WEBSOCKET__ALLOWED_ORIGINS` to the shipped origins plus `http://localhost:1420`, the Tauri dev server, which `config.toml` leaves out. Each section checks itself with the `validator` derive, and `Config::load` refuses unknown keys, empty required settings, zero durations, URLs that don't parse and settings that contradict each other: `reconnect_max` below `reconnect_initial`, `give_up_after` not above `reconnect_initial`, `ping_interval` not above `write_timeout`, an `[app] env` other than `dev`, `staging` or `prod`, or an empty `allowed_origins`. `Harness` drops a trailing `/` from `[harness] url`, and `ZumiApi` from `[zumi_api] url`, the Zumi API's address. `[zumi_api] timeout` limits each call to the Zumi API for the settings and always-allowed tools.

`[nats]` holds `url`, `credentials`, the path to a `.creds` file such as a Synadia Cloud user's, `runs_started_stream`, which must be the harness's name for the stream, and `retry_every`. An empty `url` or `credentials` counts as not set. A `url` must have the scheme `nats`, `tls`, `ws` or `wss`; the build leaves out `async-nats`'s WebSocket support, so use `nats` or `tls`.
