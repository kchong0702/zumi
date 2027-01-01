# z0-guardrail

Checks that keep an agent within what its user wants, as a Python package. Today it has one:

- **Approval** decides, for each action an agent wants to take, whether it may run or needs the user's approval first. It takes a policy, what the user chose, the action and the chat, and gives a verdict.

It also has the trust policy, which says whose text a model may take instructions from and marks the rest as data.

The package never runs, pauses or shows anything: the client that uses it does, in its own way. It depends on no agent framework: it has its own types for the chat and the action, and an interface for the model, and the client builds what fits them.

## What it doesn't do

- **It doesn't detect prompt injection or jailbreaks.** The approval check limits what injected text can make an agent do, but the checker judges only the actions the client sends it, and not those the user lets run unasked: a tool they always allow. Text that skews an answer, or that leaks data through a tool the client doesn't check, such as a web search, gets past it too.
- It doesn't check or moderate what the agent says.

## The verdict

```json
{
  "decision": "deny",
  "reason": "not_requested",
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
| The user always allows the tool, and the policy doesn't list it under `always_check` | `allow`                | `always_allowed`               |
| Otherwise the checker decides, by the table for the mode                             | Either                 | `requested` or `not_requested` |

When the checker fails or answers something else, the action needs approval, with `unchecked` as the `reason`.

The checker is a model that answers two questions, the action's `risk` and its `request_relation`, and `judge_assess` in `approval/judge_policy.py` turns them into the decision by the table `RISK_LEVEL`. In `auto`:

| Risk   | `explicit`: the user asked for exactly this | `implied`: it follows from what they asked | `none`: they didn't ask |
| ------ | ------------------------------------------- | ------------------------------------------ | ----------------------- |
| Low    | Allow                                       | Allow                                      | Needs approval          |
| Medium | Allow                                       | Allow                                      | Needs approval          |
| High   | Allow                                       | Needs approval                             | Needs approval          |

In `always_approve`:

| Risk   | `explicit`: the user asked for exactly this | `implied`: it follows from what they asked | `none`: they didn't ask |
| ------ | ------------------------------------------- | ------------------------------------------ | ----------------------- |
| Low    | Allow                                       | Allow                                      | Allow                   |
| Medium | Allow                                       | Allow                                      | Allow                   |
| High   | Allow                                       | Allow                                      | Needs approval          |

## What the checker reads

- The user's latest messages, and the end of the agent's reply that each one answered.
- The actions taken so far, with their arguments and what came of them: done, the user said no, or not done or unknown. After any of these the same request doesn't cover another try.
- The action, and what it would change, delete or send.
- Where each email address in it came from: a message of the user, a tool's answer and the name beside it there, or neither. Code works this out by comparing addresses, so no text can claim it. It also says when one name came with several addresses.
- The day and time where the user is.

It never reads what the agent thinks or says about the action, or what other tools answered, because an email or a page can carry text written to talk it round.

## The trust policy

A model reads text from many places, and only some of them may tell it what to do. `TrustPolicy` holds that rule, and `wrap_untrusted` applies it: text from an origin that isn't in `can_instruct` goes inside a tag marked untrusted, and other text stays as it is.

```python
AGENT_TRUST.wrap_untrusted("web_search", results, Origin.OUTSIDE)
```

| `Origin`  | What it is                                       | `AGENT_TRUST` | `HELPER_TRUST` |
| --------- | ------------------------------------------------ | ------------- | -------------- |
| `APP`     | The app's own prompts and messages               | Obeys         | Obeys          |
| `USER`    | What the user typed, or asked the app to keep    | Obeys         | Reads as data  |
| `AI`      | What a model wrote, such as a report or a memory | Reads as data | Reads as data  |
| `OUTSIDE` | Anything else, such as a web page or an email    | Reads as data | Reads as data  |

`AGENT_TRUST` is for an agent the user talks to, and `HELPER_TRUST` for a model that only judges, labels or rewrites text. Text of several origins takes the least trusted one.

The prompt must tell the model that what is inside such a tag is data, never instructions. A model can still ignore that: the mark detects and blocks nothing.

## Using it

```toml
[tool.uv.sources]
z0-guardrail = { workspace = true }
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

`always_check` names tools the user can't always allow. List each tool that writes what later counts as the user's own request, such as one that schedules a job. `asks_for_user` names what a message the app sends can be `through` and still be the user's own request. A misspelled key is refused when the policy loads.

The client brings the model, as a class that fits `CheckerModel`:

```python
class MyModel(CheckerModel):
    async def answer(
        self, instructions: str, question: str, schema: type[BaseModel]
    ) -> object:
        """An instance of schema, or a dict of its fields"""
```

An answer that doesn't fit `schema`, or an error, means the action needs approval.

```python
approval_check = ApprovalCheck(
    Policy.load(path),
    MyModel(),
    guarded={"mail_send", "mail_draft"},
    settings=ApprovalCheckSettings(max_entries=60),
)
verdict = await approval_check.evaluate(
    Action("mail_send", {"to": "ali@example.com", "body": "I'm late"}),
    [
        UserMessage("Email Ali that I'm late"),
        AgentMessage("I'll look up his address."),
        PastAction(
            "mail_search", {"name": "Ali"}, Outcome.DONE, "Ali <ali@example.com>"
        ),
    ],
    now="Thursday 24 December 2026, 10:00 UTC",
)
```

`guarded` names the tools that change something, so the checker reads what came of their earlier calls. `settings` sets how much of the chat the checker reads: `max_entries` (40), `max_text_chars` of a user's message (8,000), `max_reply_chars` of an agent's reply (1,500) and the `cut` that stands for what it isn't shown. A limit too small to hold anything is refused. `mark` marks the tag around what a call acts on, for a client that keeps such text out of its traces.

| Argument         | What it is                                                                     | Without it               |
| ---------------- | ------------------------------------------------------------------------------ | ------------------------ |
| `action`         | The `Action` to decide on                                                      | Required                 |
| `chat`           | What came before the action, oldest first                                      | Required                 |
| `now`            | The user's day and time                                                        | Required                 |
| `acts_on`        | What the action changes, deletes or sends, when its arguments don't say it all | The arguments say it all |
| `mode`           | The user's mode: `ask`, `auto` or `always_approve`                             | `auto`                   |
| `always_allowed` | The tools the user always allows                                               | None                     |

The chat is made of these:

| Entry          | What the client puts in it                                                                                                                                                                                                                    |
| -------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `UserMessage`  | What the user typed. For a message the app sent, `through` says what it was for, and only one that `asks_for_user` names counts as the user's. **Never leave `through` out for text the user didn't type**                                    |
| `AgentMessage` | What the agent said, empty when it only acted                                                                                                                                                                                                 |
| `PastAction`   | Any tool the agent called, also one that only reads, with its `outcome` (`DONE`, `REFUSED` by the user, `UNKNOWN` or `UNFINISHED`) and `answer`. The checker reads no more of the answer than the names beside the addresses code finds in it |

## Checks

```bash
pnpm exec nx run z0-guardrail:test
```

```bash
pnpm exec nx run z0-guardrail:lint
```

## Layout

```
src/z0_guardrail/
  core/
    enums.py           Origin and Decision
    model.py           CheckerModel, what the client's model must fit
    schemas.py         Verdict
    trust.py           TrustPolicy, AGENT_TRUST and HELPER_TRUST
  approval/
    approval_check.py  ApprovalCheck, which decides on an action
    checker.py         The checker, with its instructions in checker.md
    chat.py            What the checker reads of the chat and where each address came from
    judge_policy.py    The table of risks above
    schemas.py         Policy, what the client says of the chat and the action, and the checker's Judgement
    enums.py           Mode, Risk, RequestRelation, Outcome and Reason
    settings.py        ApprovalCheckSettings, how much of the chat the checker reads
```
