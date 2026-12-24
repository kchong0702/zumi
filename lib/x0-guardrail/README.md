# x0-guardrail

A Python package that decides, for each action an agent wants to take, whether it runs or the user is asked first. An agent adds it as LangChain middleware and gives it a policy. It builds on LangChain's `HumanInTheLoopMiddleware` for the pause.

## How it decides

A tool marked `readOnlyHint` in its metadata is never checked. For any other, the first rule that fits wins:

1. What the action acts on can't be read: it doesn't run, and the agent hears why.
2. The user's mode is `ask`, or the policy lists the tool under `always_ask`: the user is asked.
3. The mode is `always_approve`: it runs.
4. The user always allows the tool, and the policy doesn't list it under `always_check`: it runs.
5. Otherwise the mode is `auto` and the checker decides. The checker is a model that answers two questions, and `decision.py` turns its answers into the ruling:

| Risk   | The user asked for exactly this | It follows from what they asked | They didn't ask |
| ------ | ------------------------------- | ------------------------------- | --------------- |
| Low    | Runs                            | Runs                            | Asks            |
| Medium | Runs                            | Runs                            | Asks            |
| High   | Runs                            | Asks                            | Asks            |

A checker that fails or answers something else means the user is asked. It also writes one sentence for the user, which the client can show with the action.

## What the checker reads

- The user's latest messages, and the end of the agent's reply that each one answered.
- The actions taken so far, with their arguments and what came of them: done, the user said no, or not done or unknown. After any of these the same request doesn't cover another try.
- The action, and what it would change, delete or send.
- Where each email address in it came from: a message of the user, a tool's answer and the name beside it there, or neither. Code works this out by comparing addresses, so no text can claim it. It also says when one name came with several addresses.
- The day and time where the user is.

It never reads what the agent thinks or says about the action, or what other tools answered, because an email or a page can carry text written to talk it round.

## Using it

```toml
[tool.uv.sources]
x0-guardrail = { workspace = true }
```

```yaml
about: A mail assistant for one person.
always_ask: [mail_delete_forever]
always_check: [schedule_job]
risky:
  - Sending a password or bank details
fine:
  - Saving a draft
asks_for_user: [schedule]
```

`always_check` names tools the user can't always allow. List each tool that writes what later counts as the user's own request, such as one that schedules a job. `asks_for_user` names the `lc_source` of messages the app writes that carry the user's own request. A misspelled key is refused when the policy loads.

```python
guard = GuardrailMiddleware(tools, Policy.load(path), model)
agent = create_agent(chat_model, tools, middleware=[guard], checkpointer=saver)
```

`model` makes a new chat model for each check. Subclass the middleware and override what the client knows:

| Method        | Gives                                                                             | Without it                        |
| ------------- | --------------------------------------------------------------------------------- | --------------------------------- |
| `choices`     | The user's mode and the tools they always allow                                   | `auto`, and none always allowed   |
| `now`         | The user's day and time                                                           | The time in UTC                   |
| `read_target` | What a call acts on as it is now; raises `UnreadableTarget` when it can't be read | Nothing, the arguments say it all |
| `ran_unasked` | Nothing; called after an action that ran without asking worked                    | Nothing is recorded               |

A waiting action is LangChain's `ToolApprovalRequest`. Its `description` holds what `load_shown` reads: what the call acts on, and the checker's sentence. `mark` marks the tags around both what a call acts on and that sentence, for a client that keeps such text out of its traces.

## Checks

```bash
pnpm exec nx run x0-guardrail:test
```

```bash
pnpm exec nx run x0-guardrail:lint
```

## Layout

| Path                             | What it holds                                                                    |
| -------------------------------- | -------------------------------------------------------------------------------- |
| `src/x0_guardrail/policy.py`     | `Policy` and `Mode`, what a client and its user choose                           |
| `src/x0_guardrail/middleware.py` | `GuardrailMiddleware`, which rules on each call and pauses the ones to ask about |
| `src/x0_guardrail/checker.py`    | The checker, with its instructions in `checker.md`                               |
| `src/x0_guardrail/decision.py`   | The table above                                                                  |
| `src/x0_guardrail/history.py`    | What the checker reads of the chat                                               |
| `src/x0_guardrail/origins.py`    | Where each address came from                                                     |
