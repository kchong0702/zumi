# agent-runtime

The agent runtime is the Rust core that keeps the Zumi harness's runs. It holds each thread's run queue, the notices that a run ended, and the LangGraph checkpoints, all in Postgres. The harness starts it as a child process and calls it over gRPC on a private Unix socket.

It serves `RunService`, `ThreadService`, `CheckpointService`, `WorkerService` and `grpc.health.v1.Health`.

The `agent-runtime` wheel holds the binary and the `agent_runtime` Python package, which a harness uses to start the runtime, call it, run its graphs' runs and keep LangGraph checkpoints in it:

```python
from contextlib import aclosing

from agent_runtime import AgentRuntime, GraphHandler, RunContext
from agent_runtime.langgraph import RuntimeCheckpointer, run_graph


async def chat(ctx: RunContext) -> bytes | None:
    async with aclosing(run_graph(ctx, graph, decode(ctx.input))) as parts:
        async for namespace, mode, chunk in parts:
            await ctx.emit(mode, encode(chunk))
    return None


async with AgentRuntime.start(settings) as runtime:
    graph = builder.compile(checkpointer=RuntimeCheckpointer(runtime))
    async with runtime.worker({"chat": GraphHandler(chat)}):
        await runtime.runs.create(thread_id, "chat", run_id=run_id, input=body)
        async for frame in runtime.runs.join_stream(run_id):
            ...
```

A `GraphHandler`'s `retry_on` lists the errors worth another attempt, such as a dropped database connection. Such an error puts the run back in the queue, which costs it an attempt, and the run ends as an error with code `attempts_exhausted` after `leases.max_attempts` attempts. Any other error ends the run as an error with code `unhandled`.

- [Architecture](docs/architecture/overview.md): the services, the tables, how a run moves through the queue, leases, streams and the checkpoints.
- [Getting started](docs/development/getting-started.md): running it locally, migrations and checks.

```bash
pnpm exec nx run agent-runtime:migrate
```

```bash
pnpm exec nx run-many -t lint format:check typecheck test check-generated -p agent-runtime
```

## Layout

The Rust code keeps its SQL in `storage/`, a file per table, as [River's Rust crate](https://github.com/riverqueue/river/tree/master/rust/riverqueue) does. River keeps its types at the crate root and has no models or services layer; `models/` and `services/` are this crate's own. It follows [the Rust coding guidelines](../../apps/channel-service/docs/development/coding-guidelines.md), and the Python code [the harness's coding guidelines](../../apps/harness/docs/development/coding-guidelines.md).

| Path                             | What it holds                                                                                                                                                    |
| -------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `proto/agent_runtime/v1/`        | The gRPC contract, a file per resource and a file per service                                                                                                    |
| `migrations/`                    | The tables, in the `agent_runtime` schema                                                                                                                        |
| `src/server.rs`                  | Binds the socket, serves the services and stops when the parent closes stdin                                                                                     |
| `src/models/`                    | Ids, statuses, the run, thread and lease types, and where a new run goes, with no database or gRPC code                                                          |
| `src/services/`                  | One file per gRPC service: `RunService` with `StreamRun` and the ended runs, `ThreadService`, `CheckpointService` and `WorkerService.Lease`                      |
| `src/storage.rs`, `src/storage/` | The pool, the migrations, and the SQL on the tables, a file per table: the queue order, promotion, yields, the pause and the one end procedure live in `runs.rs` |
| `src/worker/`                    | The lease rules and background loops: the held leases, closing a lease, the heartbeat, fail-stop, cancels and the sweep                                          |
| `src/signals.rs`                 | Postgres `LISTEN`/`NOTIFY`, shared by every waiting call                                                                                                         |
| `tests/integration/`             | One test program that starts the server on a temporary socket against a test database                                                                            |
| `python/agent_runtime/`          | The Python package; `generated/` holds the gRPC stubs, made by the `proto` target                                                                                |
| `python/tests/`                  | pytest tests that start the built binary against a test database, with fake graphs only                                                                          |

## Libraries

| Need            | Library                                                      |
| --------------- | ------------------------------------------------------------ |
| gRPC            | `tonic`, with `tonic-health` and `tonic-types` error details |
| Proto compiling | `protox`, so the build needs no `protoc`                     |
| Postgres        | `sqlx`, with `query!` checked against `.sqlx/`               |
| Trace of a call | `telemetry`'s `OtelGrpcLayer`                                |
| Python wheel    | `maturin`, with `bindings = "bin"`                           |
| Python gRPC     | `grpcio`, with stubs from `grpcio-tools` and `mypy-protobuf` |
| Python models   | `pydantic`                                                   |

## Attribution

`src/storage/checkpoints.rs` ports the delta channel history query of [`langgraph-checkpoint-postgres`](https://github.com/langchain-ai/langgraph/tree/main/libs/checkpoint-postgres) 3.2.1 to this crate's tables. That code is under the MIT License:

```text
MIT License

Copyright (c) 2024 LangChain, Inc.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
