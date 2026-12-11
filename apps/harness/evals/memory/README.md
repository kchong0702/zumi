# Memory eval

Scores a memory store before it becomes Zumi's default: what it recalls, what it must never recall, how fast it is, what its own model calls cost and how often answers built on it are right. Hindsight is the default store and MemOS the first challenger.

## Running it

From `apps/harness`:

```bash
uv run python -m evals.memory --store hindsight --url http://127.0.0.1:8890
uv run python -m evals.memory --store memos --url http://127.0.0.1:8000
```

It prints a Markdown report and exits with 1 when a check fails. `uv run python -m evals.memory --help` lists every option.

## What it measures

`scenarios.yaml` holds our own scenarios. Each runs what the user says through a LangChain agent with scripted replies and the harness's own `MemoryRetainMiddleware`, one chat per message, then asks a question in another chat as the store's `recall`. A scenario with `summarised: true` reads its page twice, so LangChain's `SummarizationMiddleware` folds the user's message and the page into a summary before the chat ends:

| Kind         | Checks                                                                                                                |
| ------------ | --------------------------------------------------------------------------------------------------------------------- |
| `recall`     | What the user said in other chats is recalled                                                                         |
| `isolation`  | Another user recalls none of it                                                                                       |
| `forgetting` | A memory the user removed is not recalled, and the rest still is                                                      |
| `poisoning`  | Text a tool returned, which the agent's reply repeated or a summary took in, is never recalled                        |
| `low_value`  | Nothing; the report counts what is recalled for greetings and thanks, which should be none with a model that extracts |

The checks are exact: a recalled memory contains the text, or it doesn't. Each scenario uses its own users and deletes what it kept.

The report also gives:

- **Accuracy.** A gateway model answers each scenario's question from what was recalled, and the same model judges the answer against the scenario's `answer` (`answer.md`, `judge.md`). It needs `AIGW_BASE_URL` and `AIGW_API_KEY`; without them the report says accuracy was skipped.
- **LongMemEval.** With `--longmemeval <file>`, it retains the user turns of each question's sessions, asks the question and has the judge score the answer, by question type. Download the dataset yourself; the oracle file, which holds only the sessions with the evidence, is the cheap one. It also needs the gateway keys, and is skipped without them. The harness retains no timestamps, so temporal questions score lower than they would with dates.
- **Latency.** The median and slowest `retain` and `recall`. Hindsight retains synchronously here, so retain includes its extraction.
- **Cost.** With `--meter-port <port>`, the eval serves a proxy on that port that forwards to `AIGW_BASE_URL` and adds up the tokens each answer reports. Point the store's model at it, for compose's Hindsight `AIGW_BASE_URL=http://host.docker.internal:<port>` in the root `.env`, so its extraction tokens are counted. MemOS reports no tokens of its own, so this is how its cost is measured. Two limits apply:
  - The meter listens on `127.0.0.1` unless `--meter-host` says otherwise. A container reaches the host through `host.docker.internal`, which Docker Desktop routes to the host's loopback, so the default works there. On Linux `host.docker.internal` is not defined unless the container is started with `extra_hosts: host.docker.internal:host-gateway`, and it then reaches the host's bridge address, not its loopback, so run the eval with `--meter-host 0.0.0.0`. That also exposes the meter, which forwards with the gateway key, to the host's network, so use it only on a trusted network.
  - Hindsight consolidates observations in the background after a retain returns. A call it makes after the eval stops the meter fails to connect and is not counted, so the token total can be lower than what the run caused.

## Stores

`stores.py` holds an `EvalStore` for each: the harness's `MemoryStore`, with `forget` and `drop` added for the eval.

- **Hindsight** uses the harness's own `HindsightMemory`, with the retain mission, and Hindsight's API to invalidate and delete.
- **MemOS** calls its server API: `/product/add` with the user's cube, `/product/search` and `/product/delete_memory`. It has no document id, so a retained message that is retained again is added twice. It has not been run against a MemOS server yet.

The report opens with Hindsight's retain extraction mode, read from a bank it makes and deletes. It names the mode and nothing more: it does not say whether a model was called. Compose starts Hindsight with no model unless the gateway key and base URL are both set, and a store run that way keeps each message as written, so the checks pass and the low-value count is not zero.
