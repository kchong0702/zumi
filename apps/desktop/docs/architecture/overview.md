# Architecture

The app has two sides in one process group:

| Side                             | Does                                                                                                                                                   |
| -------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Rust, in `src-tauri/`            | Opens the window, signs the user in, keeps their session in the OS keychain, hands out app tokens and takes the user through a provider's consent page |
| React, in `src/`, in the webview | Everything the user sees                                                                                                                               |

The webview reaches the Rust side only through Tauri commands. `src-tauri/capabilities/default.json` lists what else it may use, and `src-tauri/src/lib.rs` adds the HTTP plugin for the Zumi API's address alone.

## Layout

```text
src/
  app/            the router, the providers and the shell around every page
  features/
    auth/         sign-in, sign-out and the guard on signed-in pages
    chat/         the chat page, the conversation every chat shows, the ask box, the socket and the run store
    experiments/  the page of an experiment's code, its runs, and adding a result to a note
    home/         the first page
    marketplace/  the skills and MCP servers: approving, installing, connecting an account and removing them
    navigation/   the pages, the Capabilities dialog and the command palette
    notes/        the note page with its subject's chat, the list of notes by subject and the recent ones
    research/     the research page: asking, plans that wait and research that runs
    schedule/     the jobs Zumi runs at set times: pausing, editing and deleting them
    usage/        the Usage page: what Zumi spent, and the daily spend limit
  i18n/           every text the user reads, in locales/en.json
  shared/
    api/          the query client, the session, requests to the Zumi API and what more than one feature asks it for
    components/   pieces more than one feature draws
    lib/          small helpers
    theme/        colours, fonts and the light or dark choice
src-tauri/
  src/
    auth/
      domain.rs   the access token
      service.rs  signing in, renewing and signing out
      handlers.rs the sign-in page and the commands: sign_in, cancel_sign_in, access_token and sign_out
      zumi_api.rs the session at the Zumi API
      keychain.rs the session token in the OS keychain
      error.rs    the errors, as codes for the webview
    authorization/
      domain.rs   one trip through the system browser: PKCE, state and the callback
      service.rs  the loopback port and the time limit, opening the page and focusing the window
      error.rs    the errors, as codes for the webview
      return_to_zumi.html the page the browser ends on
    marketplace/
      domain.rs   the check that a consent page is https
      handlers.rs the commands: start_connection, finish_connection and cancel_connection
  capabilities/   what the webview may call
  tauri.conf.json the window, the bundle and the content security policy
tests/            Vitest tests, laid out as src/
```

A feature holds its own `api/`, `queries/`, `hooks/`, `components/`, `pages/`, `state/` and `lib/`, and other code imports it only through its `index.ts`.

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
- **One trip through the browser at a time.** Signing in and [connecting an account](#marketplace) share `src-tauri/src/authorization/`. Starting another or pressing Cancel stops the one that waits. It gives up after five minutes.

`tauri-plugin-oauth` listens for the callback, `oauth2` makes the PKCE pair and the state, and `keyring` uses Keychain, Credential Manager or Secret Service.

## Chat

The app talks to two services. The Zumi API opens the user's chats and holds their history. The channel service's `/ws` carries live runs: each message the user sends starts one run, whose id is the message's id.

There is one general chat and one chat per subject of the user's notes. `Conversation`, `AskBox` and the hooks take an optional `subject`: without one they are the general chat. Each chat is its own thread, `POST /api/threads` with `{"kind": "general"}` or `{"kind": "note", "subject": "Kubernetes"}`, and a live run knows its thread, so it shows only in its own chat.

```mermaid
flowchart LR
  page["Conversation and AskBox"] --> hooks["hooks/useChat.ts"]
  hooks --> queries["queries/chat.ts: the thread"]
  hooks --> messages["queries/messages.ts: its history, a page at a time"]
  hooks --> store["state/chatStore.ts: live runs"]
  hooks --> quizzes["queries/quizzes.ts: its quizzes"]
  hooks --> experiments["queries/experiments.ts: its experiments"]
  hooks --> approvals["queries/approvals.ts: its approvals, and when to ask"]
  quizzes --> http
  experiments --> http
  approvals --> http
  messages --> http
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
  A->>C: message {id, text, threadId, mode, timezone}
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
- An `error` with `daily_limit_reached`, at the user's daily limit, or `research_off`, for research the user turned off in [Capabilities](#capabilities), means the harness refused the run at its start. The run is `refused` with the error's `message`, the harness's own text, which shows as Zumi's answer instead of a failure to send again.
- A `RUN_STARTED` of a run the app doesn't know adds the run to its `threadId`'s chat. Zumi started it on its own once background research ended, or the user wrote on another device. The history then loads again, for the message it answers, if there is one. Without one, a run that fails or is stopped shows nothing, because the harness tries again.

**History** loads 50 messages at a time, older ones as the user scrolls up. `conversationOf` puts a reply under its own message and shows a live run in place of its history. The app resumes, from its start, the run of every message on the newest page that has no reply, such as after a restart in the middle of one. While Chat is open the history reloads every 30 seconds, for what the app has no live events of, such as a reply that ended while it was closed. A message the history marks `scheduled` came from a [scheduled job](#schedule), so it is shown as "From your schedule" instead of as the user's own. The Zumi API starts its run, not the channel service, so the app can't follow it: the message and the answer each show with the next reload.

History holds only the content of messages, so an answer from an earlier session shows no steps, mode or agent name.

**Files** go with a message, in every mode and every chat.

- **Attaching.** The paperclip in `AskBox` picks files, files dropped anywhere on the window go to the box on the page (`useFileDrop`), and so do files and screenshots pasted into it. Text copied from Word or a web page often brings a picture of itself; it is pasted as text. `useAttachments` sends each file to `POST /api/uploads` at once. The message can be sent when every file is up. A file over 20 MB, a file past the tenth or one Zumi can't read says so in the box and has to be removed first. The Zumi API decides what can be read: pictures, PDFs, Word documents, web pages, code and text.
- **Drops.** `dragDropEnabled` is off in `tauri.conf.json`, so the page gets drops itself. `useStayOnDrop` keeps the window from opening a file that is dropped where nothing takes it.
- **Pictures.** `lib/readyPicture.ts` redraws a picture that is over 1 MB, wider or higher than 2000 pixels, or of a kind the models don't take, such as HEIC or a moving GIF, as a JPEG of at most 2000 pixels a side. One the window can't open is refused.
- **In the message.** A message's `content` is a list of [AG-UI 1.0 content parts](https://docs.ag-ui.com): a `text` part with what the user typed, then one part per file. `lib/attachments.ts` makes a file's part from the upload's answer: an `image` part when its `mediaType` is a picture and a `document` part for any other file, with `source` `{"type":"file","value":<sha256>,"provider":"zumi","mimeType":<mediaType>}` and `metadata` `{"filename":<the file's name>}`. The chat shows the text and the files under the message from those parts, also from history, which may hold a message's content as parts or as plain text. An answer that lists such a file as a source says "your file" instead of its `asset:<sha256>` reference, and one that links it as `[name](asset:<sha256>)` says its name. Editing a queued message changes only its text part and keeps its file parts.
- **Afterwards.** `SentFile` shows a picture from `GET /api/uploads/<sha256>/content` and asks with `HEAD` whether another file is still there. Its bin deletes the file with `DELETE /api/uploads/<sha256>`, after asking; every message with that file then shows it as deleted. Removing a file from the box before sending only takes it off the message.

```mermaid
sequenceDiagram
  participant A as App
  participant P as Zumi API
  participant C as Channel service
  A->>P: POST /api/uploads, the file, app token
  P-->>A: {sha256, mediaType}
  A->>C: message, content [text "Sum this up", document slides.pdf sha256]
  Note over P: the research agent reads the file from here
```

**Approvals** are what Zumi stops to ask before it changes something, such as sending an email. They come from `GET /api/approvals?threadId=<id>`, one page for each page of messages the chat has loaded (`fetchLoadedPages` in `queries/messages.ts`), so scrolling up brings older cards with their messages and one that waits is on the newest page. They load again whenever a run starts, ends or is answered, so a card is the same after a restart and on another device. They also load every 30 seconds, for what a scheduled job asks.

- **A2UI draws the card.** Each approval's `card` is a message in [A2UI](https://a2ui.org) 1.0 that names a component and holds its data. `ApprovalSurface` hands it to A2UI's `MessageProcessor` and `A2uiSurface`, and `lib/cardCatalog.tsx`, the catalog `zumi-cards`, draws `ApprovalCard` for it. How the card looks and what it says stay in the app; a new kind of card needs a new entry in the catalog. A card that changes is updated in place, so what the user typed stays. The app names the catalogs it can draw in the `A2UI-Renderer-Capabilities` header of the request, and gets `card: null` for a card of another. Such a card, or one it can't read, says to update the app, and a typed "yes" doesn't answer a `null` one.
- `ApprovalCard` shows under the reply of the run that asked, with everything the action would do. A waiting card whose run isn't in the chat, such as one another card's answer led to, shows at the end. No card takes an answer while Zumi is working in the chat, and a message sent meanwhile answers none. `lib/approvalFields.ts` orders its fields, and any field it doesn't know is shown too. When the action changes, deletes or sends something that exists, such as an event, the card's `target` holds it as it was: the card shows it with the ids left out, and each changed field with what it was before struck through. A forwarded email shows under its own heading. `ApprovalFields` renders the text of an email Zumi wrote as Markdown, as it will arrive, with each link's address written out, and an email or draft that already existed as plain text. `chat.approval.actions` in `en.json` names each tool; one without a name asks with the tool's own name, such as "Let Zumi do “notion archive”?".
- **Allow once**, **Always allow**, **Edit** and **Deny** are the card's A2UI actions. `ApprovalSurface` checks one against `approvalDecision` and sends it as `decide_approval` on the socket, as a run of its own. **Always allow** sends the name of the card's tool from its action, as `{"type":"always_allow","tool":"<tool>"}`. A button without an action in the card doesn't show, such as **Always allow** on a deletion.
- An account's provider may ask its own questions after the user allowed an action, such as Google before an email goes to someone else. They come as a card of their own, whose `requests` holds them by key; for an action Zumi asks about it is null. `ProviderRequests` shows each question's `message` as Markdown, then for a `form` question a field for each property of its `requested_schema`: a text or number box, a checkbox for a yes or no, and a list for one with `enum` or `oneOf`, filled with its `default` and marked when it is `required`. A `url` question links to its page, and the card has a button to say it is done. **Send** goes as `{"type":"edit","args":{"<key>":{<field>:<value>},"<url key>":null}}`, **Deny** as `deny`, and such a card never offers **Always allow**. Once answered, its `args` hold what the user gave, which the card shows under each question.
- A message sent while exactly one action waits carries its id as `interruptId`, so a typed "yes" allows it. With two waiting it carries none, and Zumi asks which.
- An action Zumi did without asking, because the user clearly asked for it, always allows it or chose **Always approve**, shows the same card with what was done. `reason` is one sentence on what to know about the action, shown under the card's title; it is null when nothing checked the action.
- `ApprovalModeSelect`, in the box of Zumi's chat and on Home, picks when Zumi asks first: **Ask**, before every change; **Auto**, the default, where a checker in the harness lets through what the user clearly asked for; or **Always approve**, never, but for deleting an event. The choice is the `approvals` of `/api/preferences`, so it holds on every device and for scheduled jobs. It doesn't show until it has loaded.
- `ModeSelect` and `ApprovalModeSelect` share `MenuSelect`, a menu with a heading and an icon and a line of text for each choice.

**Quizzes** come from `GET /api/quizzes?threadId=<id>`, with what the user has answered, so a card is the same after a restart. The app doesn't read them from the live run: when a run's `write_quiz` or `mark_quiz` step ends, it asks for the list again, and for the topics' levels.

- `QuizCard` shows under the reply of the run that wrote the quiz, one question at a time. A check question after an answer is a quiz of one optional question.
- Picking an option, or sending a typed answer, sends `POST /api/quizzes/{id}/answers`. The API marks it, so the app never holds the right answer of a question the user hasn't answered. An answer that isn't taken stays typed, and the card says why: `daily_limit_reached` is a typed answer, which a model marks, at the daily limit.
- A typed answer is marked by a model, which can take some seconds. The card says so meanwhile and takes no second answer.
- The topic's level moves with the last answer, and the card says what it did to the level.
- Questions and options come from the agent and show as plain text.

**Experiments** come from `GET /api/experiments?threadId=<id>`, a page for each loaded page of messages as approvals do, so a card is the same after a restart. The app asks for the list again when a run's `declare_experiment` or `run_experiment` step ends, and once more when that run ends, because only then is the code in the user's notes.

- `ExperimentCard` shows under the reply of the run that did the experiment: whether the result supports the claim, the claim, the numbers it gave, what the claim needed, how long it took and where the code is. The API records no sentence for the result, so the card makes one from the numbers.
- **Add to note** sends `POST /api/experiments/{name}/note`. In a subject's chat the result goes in the open note. The general chat has no open note and an experiment doesn't say which note it is about, so `NotePicker` lets the user choose. A failed experiment has no result to add, so it has no button. `AddToNote` is shared with the experiment's page.
- **Open code** opens the [experiment's page](#experiments), for a failed experiment too.
- **Added to** comes from the list of notes, where each note names the results it shows, so it is right after the user renames a note in Obsidian. The card names the notes that show its own result, and the experiment's page every note that shows any of them, each with its own Undo.
- **Undo** sends `DELETE /api/experiments/{name}/note?run=<run>&note=<path>`, which takes the result out of that note, puts back the earlier one it replaced and keeps everything else. When the user changed the result itself, the API answers 409, the note stays as it is and the card says so.
- Both change the user's notes, so the open note and the list of notes load again after them.
- Claims come from the agent and show as plain text. An answer's `[run_12:accuracy]` marks, which say where a number is from, are hidden.

A check question at the end of a deep research report isn't listed for the general chat, so the app doesn't show it.

A reply comes in uneven pieces, so `useSmoothText` in `src/shared/lib/` types it out at 120 characters a second, faster when it falls behind. A finished answer, and the text a reply already has when the user comes back to its page, show at once. So does every piece when the user asked their system for less motion. A reply the app resumes after a restart types from its first piece, and catches up within a few seconds.

A reply is markdown. Web links open in the browser, any other link is plain text, and a picture shows as a link, because the content security policy loads none from the internet. Notes share this in `src/shared/components/Markdown.tsx`. Known tools have a line under `chat.steps` in `en.json`, and any other tool shows as "Working on it".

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

**A decision** (start, edit or discard) is a run in the run store, sent, sent again after a reconnect and followed like a message's run. It is on the research's own thread, and Chat shows only the runs of the general chat. A discarded plan leaves the list at once, and comes back if the discard fails. When a decision fails and the plan still waits, its row says so. At the daily limit starting or changing a plan is refused at its start with `daily_limit_reached`: the row shows the harness's text, and the plan can be started later. The row keeps the change the user typed until they get a new plan. When the research ended with it, such as after a model error, it leaves the list and the page says that it stopped. A decision names the plan it is on, so one made on an outdated list fails instead of starting a plan the user hasn't seen.

**Cancel** shows only once the research has started, because the channel service can stop only a run that came through it.

## Notes

The research agent writes notes into the user's wiki, a folder per subject. The app only reads them:

| Request                      | Gives                                                                       |
| ---------------------------- | --------------------------------------------------------------------------- |
| `GET /api/wiki/notes`        | Every note, newest first, for the notes panel, recent notes and ⌘K          |
| `GET /api/wiki/notes/{path}` | A note's markdown, with the quote, source and file behind each of its marks |
| `GET /api/wiki/files/{path}` | A picture, diagram or video in a note                                       |
| `GET /api/sources/{sha256}`  | A redirect to the saved copy of a source                                    |
| `GET /api/topics`            | How well the user knows each topic, also read by Chat after an answer       |

```mermaid
flowchart LR
  content["A note's markdown"] --> math["remark-math"]
  math --> syntax["lib/noteSyntax.ts: citations, outdated claims, embeds, note links, callouts, video parts"]
  syntax --> skip["react-markdown, raw HTML dropped"]
  skip --> katex["rehype-katex"]
  katex --> parts["CitationButton, Picture, Diagram, VideoPart"]
```

**Levels** belong to topics, so a note takes the level of the topic named like its title or its file, and is new without one.

**Citations** are numbered by source, in the order the note first cites them, and the sources list under the note has the same numbers. A quote, source or file the API couldn't find shows as missing in its place. A claim the agent wrapped in `==[outdated] …==`, because its source has changed, is highlighted as outdated.

**The subject's chat** opens on the right of a note, from the bar under it, and stays open from note to note. The subject is the first folder of the note's path, so a note outside any folder has no chat. When the page is narrow, the chat covers the note. Its answers go through `NoteBody`, with the same rules as notes. An answer ends with a list of the sources it cites, which `lib/citedAnswer.ts` takes off and puts behind the numbers. The list has no quotes, so a citation shows its quote only when the open note cites the same lines.

Each message says which note is open, so "explain this part" is about that note. **Quiz me** sends "Quiz me on this note." as an ordinary message, and the quiz shows in the chat (see [Chat](#chat)).

**An open note** reloads every 30 seconds, as the list does, so it changes on screen when research rewrites it.

**Notes hold text and files from the web, so nothing in them is trusted:**

- Raw HTML is dropped. The one exception is the YouTube part the agent writes, which `noteSyntax.ts` reads for its address and turns into a card that opens YouTube in the browser.
- SVGs, and the Mermaid diagrams the app draws, show only through `<img>`, where scripts don't run and nothing loads.
- Links open in the browser, and only `http` and `https` ones.
- The content security policy lets pictures and videos come from the app itself and from `blob:` addresses, never from the internet.

**Files** need the user's token, so `http.file` fetches them and the page shows them from an object URL, which it releases when the picture leaves the page. With reduced motion on, a GIF shows its first frame.

**A saved copy** sits behind a signed link that lasts minutes. `http.redirect` asks the Zumi API for it without following it, so the user's token never reaches the file store, and the link opens in the browser.

## Experiments

`/experiments/{name}` shows the code of one experiment in the user's notes, which they can edit and run again.

| Request                                    | Gives                                                    |
| ------------------------------------------ | -------------------------------------------------------- |
| `GET /api/experiments/{name}`              | Its runs, the last output and what the user edited       |
| `GET /api/experiments/{name}/files`        | Its files, each with the version it is at                |
| `PUT /api/experiments/{name}/files/{path}` | Saves one file as the user, over the version they opened |
| `POST /api/experiments/{name}/runs`        | Runs it, with the output as server-sent events           |

```mermaid
sequenceDiagram
  participant P as Experiment page
  participant D as Drafts on the device
  participant A as Zumi API
  P->>D: every change
  Note over P,A: 1 s without typing, Run, or leaving the page
  P->>A: PUT the file {content, sha}
  A-->>P: the new sha
  P->>D: drop the draft
  P->>A: POST runs
  A-->>P: output, as it is printed
  A-->>P: finished, or failed with why
  P->>A: load the experiment and the notes again
```

**Nothing typed is lost.** Every change goes into a draft on the device, in `localStorage` as `zumi:drafts`, and a draft goes only once its text is saved or the user gives it up. So it outlives leaving the page, restarting the app and signing out. A draft is kept under the id of the user who typed it, so another account on the device neither sees nor saves it.

- A draft is saved 1 second after the user stops typing, before a run, and when the page opens or closes.
- When a save fails, the page says that the changes are kept on this device and offers to try again. A run doesn't start after a failed save. What the user types while Run saves waits for the next save.
- A save names the version it was typed over. When the file has changed since, the API answers 409 and the user picks a version. When the newer version has the same text, it counts as saved. A file deleted since stays in the list with the user's text until they discard it.
- Saves of one experiment go one at a time.

**A run** lasts as long as the page is open. Leaving aborts the request, which stops the run, and the page says so while it runs. Output shows its last 20,000 characters. At the user's daily limit the API answers 402 before anything starts: the output says so, above what the last run printed, and the code stays as it was.

**Only Python runs.** When the script is in another language, the page says that it can be edited but not run. CUDA files are highlighted as C++ with CUDA's own words marked by `lib/languages.ts`.

**Edited code** is marked until it runs again: on the page, and in the note that has its result. `NoteBody` finds a result by the comment the API puts before it and loads that experiment to know.

The editor is CodeMirror through `@uiw/react-codemirror`. Its colours are the theme's, so it follows light and dark without a second theme.

## Schedule

The user asks Zumi in chat for a job, so the page has no form that adds one. Every message carries the device's timezone, which is how Zumi knows what "tomorrow at 8" means. `GET /api/schedules` lists the jobs. The list reloads every 5 seconds while the page is open, so a job Zumi adds, changes or runs shows by itself.

- **When** is a date, days of the week or a day of the month, each with one time. `lib/when.ts` puts it in words. Its time is in the job's own timezone, which is named only when it isn't the device's. The next and last run are shown in the device's.
- **Changing a job** sends the `version` the app read. When the job changed since, the API answers 409, nothing is saved and the page says so. The edit form keeps the version it opened with, so it never saves over a change made meanwhile.
- **A 422** means the time has passed, since the form lets nothing else wrong through.
- **A one-off** that has run stays listed as done until the user deletes it, and one that couldn't start says so. A new time turns either on again.

## Marketplace

"Skills & MCP" lists what `GET /api/marketplace` answers: skills, and MCP servers with the tools Zumi may use. The list loads again when the window gets the focus and after every change.

| Request                                    | Does                                                            |
| ------------------------------------------ | --------------------------------------------------------------- |
| `PUT /api/marketplace/{id}`                | Installs, connects or updates, at the version the user approved |
| `DELETE /api/marketplace/{id}`             | Uninstalls or disconnects, without asking                       |
| `POST /api/marketplace/{id}/authorization` | Gives the address of the provider's consent page                |

**Always allowed.** Below the items, `AlwaysAllowed` lists what the user chose "Always allow" for in the chat, from `GET /api/approvals/always-allowed`. **Ask me again** sends `DELETE /api/approvals/always-allowed/{tool}`. The list doesn't show while it is empty.

**Approval** comes before every install, update, connect and reconnect, and lists the item's permissions. The dialog keeps the item as it was when it opened, so the version sent is the one the user read. When the item changed since, the API answers `item_changed` and the card asks the user to look again.

**Connecting an account** is for any item with a `provider`. The provider's name and page come from the API, and nothing in the app is about one provider.

```mermaid
sequenceDiagram
  participant W as Webview
  participant R as Rust side
  participant B as Browser
  participant P as Provider
  participant A as Zumi API
  W->>R: start_connection
  R->>R: listen on a free port, make the state and the PKCE verifier
  R-->>W: redirect address, challenge, state
  W->>A: POST /api/marketplace/{id}/authorization
  A-->>W: the consent page's address
  W->>R: finish_connection with the state and the address
  R->>R: refuse an address that isn't https
  R->>B: open the consent page
  B->>P: the user allows it
  P-->>B: redirect to 127.0.0.1 with the code and state
  B->>R: the callback
  R->>R: check the state, focus the window
  R-->>W: code, verifier, redirect address
  W->>A: PUT /api/marketplace/{id} with them and the version
```

- While the browser is open the card says so and offers Cancel. That lives in `state/connectionStore.ts`, and each change is a mutation under the item's own key, so leaving the page and coming back shows the same.
- An update sends no authorization, because the account stays connected.
- The Zumi API redeems the code and keeps the access. The app never gets a provider's token.
- Removing an item also takes it off the [list of what is off](#capabilities), so it is on when it is installed again.
- `lib/problem.ts` turns the codes of the API and the Rust side into the messages under `marketplace.problems`. Cancelling shows none.

## Capabilities

The Capabilities dialog, opened from Home, the rail or ⌘K, shows what Zumi can use, each with a switch that takes its tools away. What is always there, such as chat, memory and schedules, isn't listed.

- **Core** is the `CORE` list in `src/features/navigation/lib/capabilities.ts`, today only Research. A new core capability is an entry there and its texts under `capabilities.core` in `en.json`.
- **Skills** and **MCP** are the [marketplace](#marketplace) items the user installed: `active`, `update_available` or `reconnect_needed`.
- **What is off** is the `capabilitiesOff` of `/api/preferences`: `research`, or an item's id. So it holds on every device, and an item that is off stays installed. The backend takes the tools away. The app shows no switch until it has loaded.

```mermaid
sequenceDiagram
  participant U as User
  participant A as App
  participant Z as Zumi API
  U->>A: turns off Research, then Gmail
  A->>A: show both as off
  A->>Z: GET /api/preferences
  Z-->>A: capabilitiesOff: []
  A->>Z: PUT /api/preferences {capabilitiesOff: [research]}
  Z-->>A: every preference
  A->>Z: GET /api/preferences
  Z-->>A: capabilitiesOff: [research]
  A->>Z: PUT /api/preferences {capabilitiesOff: [research, gmail]}
  Z-->>A: every preference
```

`changeCapabilityMutationOptions` in `src/shared/api/preferences.ts` saves a switch. Each save sends the whole list, so a mutation `scope` runs them one after another, each on the list it reads fresh from the server, so it keeps what another device changed. `useCapabilities` shows the saves that still run on top of what is saved. When one fails, only its own switch goes back, and its row says so.

**With Research off** the ask box has no mode menu, doesn't suggest research on Home and sends in `normal` mode, whatever was chosen before. On the Research page and in a note's chat, `ResearchOff` takes the place of the box and opens the dialog, a waiting plan can only be discarded, and **Quiz me** is gone. Notes, results, past chats and research that already runs stay. The backend refuses research too, so the app only has to say it early.

Home shows the first four that are on, Core first. Its Research card opens the Research page, and the others and **All capabilities** open the dialog.

## Usage

The Usage page shows what Zumi spent in the last 30 UTC days and sets the daily limit on it.

| Request                | Gives or does                                                                                                                             |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /api/usage`       | The cost and runs of each day, the models, the tools, the five most expensive runs, the default daily limit, the currency of every amount |
| `GET /api/preferences` | The daily limit, `dailyLimit`                                                                                                             |
| `PUT /api/preferences` | Saves the daily limit                                                                                                                     |

- **Agents.** The API names every agent that called a model. The app shows Zumi as "Zumi", `memory`, the model that keeps what Zumi remembers, as "Memory", and every other one, such as the helpers of the research agent, as "Research agent", in one row per model.
- **No price.** A model, run or tool without a price shows "—" as its cost. For models and runs the API answers 0 then.
- **Days** are UTC days, so today ends at midnight UTC, which the app shows in the user's time.
- **The chart** is plain CSS. Each day's cost and runs show when it is pointed at, or with the arrow keys once the chart has the focus.
- **Most expensive runs** open Chat when they were asked there, as deep research always is. A note's chat has no page of its own and note updates have no chat, so those runs open nothing.
- **The daily limit** shows as soon as the preferences load. While the usage can't be loaded it can still be changed, without the default and the reset time, which come with it.
- **Reset to default** only fills in the field. **Save** saves it, one after another with the other preferences.

**The banner** `LimitBanner` in `src/shared/components/` sits on top of every box the user asks in: Home, Chat, Research and a note's chat.

| Spent today            | Shows                                                                  |
| ---------------------- | ---------------------------------------------------------------------- |
| Below 80% of the limit | Nothing                                                                |
| From 80%               | How much is used, a link to the Usage page and a button that closes it |
| The limit or more      | That it is reached and a link to the limit. It can't be closed         |

- Closed, it comes back once at 95%, once the daily limit is changed, and again the next UTC day. What was closed is kept on the device in `localStorage` as `zumi:limit-banner`.
- The usage loads again when a run of the chat ends, when the window gets the focus and every minute, for what schedules and research spend. The limit comes from the preferences, so a saved one counts at once.
- When the usage or the limits can't be loaded, there is no banner. The box works in every case; the backend is what holds a message back at the limit.

## Navigation

`src/features/navigation/lib/pages.ts` lists the pages with their path and icon. The rail, the ⌘K palette and the breadcrumb all read it, so a new page appears everywhere once it is in the list, `src/app/App.tsx` and the `navigation.pages` texts. Add one only when its page works. ⌘K also opens the Capabilities dialog and finds notes by title. The notes panel beside the rail lists every note by subject, and is closed at first.

Only the page scrolls: the rail and the header stay in place, and no scrollbar shows.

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
