# agent-runtime

The agent runtime is the Rust core that keeps the Zumi harness's runs. It holds each thread's run queue, the notices that a run ended, and the LangGraph checkpoints, all in Postgres. The harness starts it as a child process and calls it over gRPC on a private Unix socket.

It serves `RunService`, `ThreadService`, `CheckpointService`, `WorkerService` and `grpc.health.v1.Health`.

The `agent-runtime` wheel holds the binary and the `agent_runtime` Python package, which a harness uses to start the runtime, call it, run its graphs' runs and keep LangGraph checkpoints in it:

```python
from contextlib import aclosing

from agent_runtime import AgentRuntime, RunHandler, RunContext
from agent_runtime.langgraph import GrpcCheckpointer, run_graph


async def chat(ctx: RunContext) -> bytes | None:
    async with aclosing(run_graph(ctx, graph, decode(ctx.input))) as parts:
        async for namespace, mode, chunk in parts:
            await ctx.emit(mode, encode(chunk))
    return None


async with AgentRuntime.start(settings) as runtime:
    graph = builder.compile(checkpointer=GrpcCheckpointer(runtime))
    async with runtime.worker({"chat": RunHandler(chat)}):
        await runtime.runs.create(thread_id, "chat", run_id=run_id, input=body)
        async for frame in runtime.runs.join_stream(run_id):
            ...
```

- [Architecture](docs/architecture/overview.md): the services, the tables, how a run moves through the queue, dispatch, streams and the checkpoints.
- [Getting started](docs/development/getting-started.md): running it locally, migrations and checks.

```bash
pnpm exec nx run agent-runtime:migrate
```

```bash
pnpm exec nx run-many -t lint format:check typecheck test check-generated -p agent-runtime
```

## Layout

The Rust code keeps its SQL in `repositories/`, a file per table, as [River's Rust crate](https://github.com/riverqueue/river/tree/master/rust/riverqueue) does. Only `repositories/` and `db/` contain SQL: the rules are in `services/`, which opens the transactions and calls `repositories/`. River keeps its types at the crate root and has no domain or services layer; `domain/` and `services/` are this crate's own. It follows [the Rust coding guidelines](../../apps/channel-service/docs/development/coding-guidelines.md), and the Python code [the harness's coding guidelines](../../apps/harness/docs/development/coding-guidelines.md).

| Path                                | What it holds                                                                                                                                                                                                                                                                                  |
| ----------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `proto/agent_runtime/<domain>/v1/`  | The gRPC contract, a package per domain (`thread`, `run`, `checkpoint`, `worker`), with a file per resource and a file per service                                                                                                                                                             |
| `buf.yaml`, `buf.gen.yaml`          | Buf's lint and breaking-change rules, and the Python stub generation                                                                                                                                                                                                                           |
| `migrations/`                       | The tables, in the `agent_runtime` schema                                                                                                                                                                                                                                                      |
| `src/server.rs`                     | Binds the socket, serves the services and stops when the parent closes stdin                                                                                                                                                                                                                   |
| `src/db.rs`, `src/db/`              | The pool, the migrations, and `signals.rs`: Postgres `LISTEN`/`NOTIFY`, shared by every waiting call                                                                                                                                                                                           |
| `src/domain/`                       | Ids, statuses, the run, thread and lease types, how a run ends, and where a new run goes, with no database or gRPC code                                                                                                                                                                        |
| `src/repositories/`                 | The SQL on the tables, a file per table, with `checkpoint_blobs` in `checkpoints.rs` and the queue order in `runs.rs`. It makes no decisions, and each write sends its own notices                                                                                                             |
| `src/services/`                     | One file per gRPC service: `RunService` with `StreamRun`, `ThreadService`, `CheckpointService`, and `WorkerService` with `Dispatch` and the ended runs; `queue.rs` holds what they share: starting a run, promotion, yields, the pause and the one end procedure                               |
| `src/services/worker/`              | The lease rules and background loops: the held leases, closing a lease, the heartbeat, fail-stop, cancels and the sweep                                                                                                                                                                        |
| `tests/integration/`                | One test program that starts the server on a temporary socket against a test database                                                                                                                                                                                                          |
| `python/agent_runtime/`             | The Python package: `runtime.py` with `AgentRuntime`, `client/`, `worker/`, `process/` to run the binary, `rpc/` with what the gRPC calls share, and `langgraph/`, the only part that needs the `[langgraph]` extra; `generated/<domain>/v1/` holds the gRPC stubs, made by the `proto` target |
| `scripts/protoc_gen_grpc_python.py` | A Buf plugin that runs `grpcio-tools`' `grpc_python` generator, which ships no plugin binary                                                                                                                                                                                                   |
| `python/tests/`                     | pytest tests that start the built binary against a test database, with fake graphs only                                                                                                                                                                                                        |

## Libraries

| Need            | Library                                                                                |
| --------------- | -------------------------------------------------------------------------------------- |
| gRPC            | `tonic`, with `tonic-health` and `tonic-types` error details                           |
| Proto compiling | `protox`, so the build needs no `protoc`                                               |
| Proto lint      | `buf`, from the root `@bufbuild/buf` dev dependency                                    |
| Postgres        | `sqlx`, with `query!` checked against `.sqlx/`                                         |
| Trace of a call | `telemetry`'s `OtelGrpcLayer`                                                          |
| Python wheel    | `maturin`, with `bindings = "bin"`                                                     |
| Python gRPC     | `grpcio`, with stubs that `buf generate` makes with `grpcio-tools` and `mypy-protobuf` |
| Python models   | `pydantic`                                                                             |

## Attribution

`src/repositories/checkpoints.rs` and `src/services/checkpoint.rs` port the delta channel history query of [`langgraph-checkpoint-postgres`](https://github.com/langchain-ai/langgraph/tree/main/libs/checkpoint-postgres) 3.2.1 to this crate's tables. That code is under the MIT License:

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
