# x0-guardrail

A Python package that decides, for each action an agent wants to take, whether it may run. It takes a policy, what the user chose, the action and the chat, and gives a verdict. It never runs, pauses or shows anything: the client that uses it does, in its own way.

## The verdict

```json
{
  "decision": "deny",
  "reason": "not_asked_for",
  "message": "You didn't ask to email Ali.",
  "approval": {}
}
```

| Verdict                   | The client                                      |
| ------------------------- | ----------------------------------------------- |
| `allow`                   | Runs the action                                 |
| `deny` with `approval`    | Asks a person, and runs it only once they agree |
| `deny` without `approval` | Doesn't run it, and tells the agent why         |

The fields are those of a verdict in Microsoft's [Agent Control Specification](https://github.com/responsibleai/agent-control-spec/blob/main/spec/SPECIFICATION.md#13-verdicts), without the ones nothing here needs, such as `transform`. `reason` is a code for the client, and `message` is the checker's sentence to the user, when it wrote one. `approval` is empty, since how to ask is up to the client. The package itself never gives a `deny` without `approval`; a client makes one for its own reasons, such as an action on something it can't read.

## How it decides

The first rule that fits wins:

| Rule                                                                                 | Decision               | `reason`                       |
| ------------------------------------------------------------------------------------ | ---------------------- | ------------------------------ |
| The user's mode is `ask`                                                             | `deny` with `approval` | `ask_mode`                     |
| The policy lists the tool under `always_ask`                                         | `deny` with `approval` | `always_ask`                   |
| The mode is `always_approve`                                                         | `allow`                | `always_approve_mode`          |
| The user always allows the tool, and the policy doesn't list it under `always_check` | `allow`                | `always_allowed`               |
| Otherwise the mode is `auto`, and the checker decides                                | Either                 | `asked_for` or `not_asked_for` |

When the checker fails or answers something else, the action needs approval, with `unchecked` as the `reason`.

The checker is a model that answers two questions, and `risk.py` turns its answers into the decision:

| Risk   | The user asked for exactly this | It follows from what they asked | They didn't ask |
| ------ | ------------------------------- | ------------------------------- | --------------- |
| Low    | Allow                           | Allow                           | Needs approval  |
| Medium | Allow                           | Allow                           | Needs approval  |
| High   | Allow                           | Needs approval                  | Needs approval  |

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
guardrail = Guardrail(Policy.load(path), model, guarded={"mail_send", "mail_draft"})
verdict = await guardrail.evaluate(call, messages, now, acts_on, mode, always_allowed)
```

`model` makes a new chat model for each check. `guarded` names the tools that change something, so the checker reads what came of their earlier calls. `mark` marks the tag around what a call acts on, for a client that keeps such text out of its traces.

| Argument         | What it is                                                                   | Without it               |
| ---------------- | ---------------------------------------------------------------------------- | ------------------------ |
| `call`           | The LangChain tool call to decide on                                         | Required                 |
| `messages`       | The chat as LangChain messages, ending with the message that makes the call  | Required                 |
| `now`            | The user's day and time                                                      | Required                 |
| `acts_on`        | What the call changes, deletes or sends, when its arguments don't say it all | The arguments say it all |
| `mode`           | The user's mode: `ask`, `auto` or `always_approve`                           | `auto`                   |
| `always_allowed` | The tools the user always allows                                             | None                     |

The outcome of an earlier call is read from its answer: a failed one whose LangChain notification source is `hitl_interrupt_decision` is one the user said no to.

## Checks

```bash
pnpm exec nx run x0-guardrail:test
```

```bash
pnpm exec nx run x0-guardrail:lint
```

## Layout

| Path                            | What it holds                                              |
| ------------------------------- | ---------------------------------------------------------- |
| `src/x0_guardrail/policy.py`    | `Policy` and `Mode`, what a client and its user choose     |
| `src/x0_guardrail/guardrail.py` | `Guardrail`, which decides on a call                       |
| `src/x0_guardrail/verdict.py`   | `Verdict`, what it gives, with its `Decision` and `Reason` |
| `src/x0_guardrail/checker.py`   | The checker, with its instructions in `checker.md`         |
| `src/x0_guardrail/risk.py`      | The table of risks above                                   |
| `src/x0_guardrail/history.py`   | What the checker reads of the chat                         |
| `src/x0_guardrail/origins.py`   | Where each address came from                               |
