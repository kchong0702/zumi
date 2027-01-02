# Agent runtime architecture

The agent runtime keeps the harness's runs in Postgres: which run each thread is on, which runs wait behind it, which ended and still need their end handled, and the LangGraph checkpoints. Each harness process starts one runtime as a child process and calls it over gRPC on a private Unix socket. Every runtime shares one Postgres schema, so harness replicas need no leader and no calls between them. Read this page before you change how the runtime is put together, and [getting started](../development/getting-started.md) to run it.

```mermaid
flowchart LR
  harness[Harness process] -- "gRPC on unix socket" --> runtime
  harness -- "stdin pipe: closes when the harness exits" --> runtime
  subgraph runtime[agent-runtime]
    runs[RunService] --> queue[queue: start, promote and end a run]
    threads[ThreadService] --> queue
    worker[WorkerService: dispatch, ended runs, heartbeat, sweep] --> queue
    runs & threads & worker & queue --> repositories[repositories: the SQL on the tables]
    checkpoints[CheckpointService] --> repositories
    signals[signals: one LISTEN connection]
  end
  repositories --> db[(agent_runtime schema)]
  db -- "NOTIFY run_pending, run_cancels, run_events, ended_runs" --> signals
  signals --> worker
  signals --> runs
```

## Services

The contract is in `proto/agent_runtime/`, a versioned package per domain whose folder matches its name, as [AIP-191](https://google.aip.dev/191) and [Buf's style guide](https://buf.build/docs/best-practices/style-guide/) say: `agent_runtime.thread.v1`, `agent_runtime.run.v1`, `agent_runtime.checkpoint.v1` and `agent_runtime.worker.v1`. Each has a file per resource, such as `run/v1/run.proto`, and a file per service, such as `run/v1/run_service.proto`, whose calls each take a `<Call>Request` and return a `<Call>Response`. `worker/v1/dispatch.proto` holds the messages of the `Dispatch` stream. An enum lives with its domain, and `WorkerService` imports the run and checkpoint types it carries. `buf lint` checks these rules. Ids are UUIDs that the caller chooses.

| Service             | Calls                                                                                                                      | What they do                                                                                                                                   |
| ------------------- | -------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `RunService`        | `CreateRun`, `GetRun`, `ListRuns`, `UpdateRun`, `SendRunNow`, `CancelRun`, `StreamRun`                                     | Add a run to a thread's queue, read and page through runs, change or stop one, and follow its events                                           |
| `ThreadService`     | `GetThread`, `CancelThread`, `ReleaseThread`, `DeleteThread`                                                               | Read a thread, cancel all its runs, lift its pause, or delete it                                                                               |
| `WorkerService`     | `Dispatch`, `PullEndedRuns`, `AcknowledgeEndedRuns`                                                                        | Hand a pending run to a worker, carry its events, checkpoints, steers and end, and hand out the ended runs the worker has not acknowledged yet |
| `CheckpointService` | `GetCheckpointTuple`, `ListCheckpoints`, `GetDeltaChannelHistory`, `PutCheckpoint`, `PutWrites`, `DeleteThreadCheckpoints` | LangGraph's checkpointer, for reads and for writes made outside a run                                                                          |
| `Health`            | `Check`, `Watch`                                                                                                           | `SERVING` while the runtime takes calls, `NOT_SERVING` once it stops                                                                           |

A refused call carries a gRPC code and an `ErrorInfo` with the domain `agent-runtime` and one of these reasons:

| Reason                | Code                  | When                                                                                                                                        |
| --------------------- | --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `RUN_NOT_FOUND`       | `NOT_FOUND`           | No run has that id, or its thread was deleted                                                                                               |
| `THREAD_NOT_FOUND`    | `NOT_FOUND`           | No thread has that id, or it was deleted                                                                                                    |
| `RUN_ON_OTHER_THREAD` | `ALREADY_EXISTS`      | The run id is already used on another thread                                                                                                |
| `THREAD_NOT_IDLE`     | `FAILED_PRECONDITION` | A `reject` run on a busy thread, or a checkpoint write while a run holds the thread; the metadata gives `thread_status` and `active_run_id` |
| `THREAD_CHANGED`      | `FAILED_PRECONDITION` | An answer or `ReleaseThread` names a pause the thread no longer has; the metadata gives `thread_status` and `interrupted_by`                |
| `RUN_NOT_QUEUED`      | `FAILED_PRECONDITION` | `UpdateRun`, `SendRunNow` or a queued-only `CancelRun` on a run that already started                                                        |

## Tables

| Table               | Holds                                                                                                     |
| ------------------- | --------------------------------------------------------------------------------------------------------- |
| `threads`           | `status` (`idle`, `busy`, `interrupted`, `deleted`) and `interrupted_by`, the run whose pause it waits on |
| `runs`              | Each run's input, status, strategy, attempts, cancel reason, result or error, and `end_due_at`            |
| `run_events`        | The events a run sent, by attempt, written through its dispatch stream                                    |
| `checkpoints`       | Each checkpoint, with `seq` giving the order it was written in                                            |
| `checkpoint_blobs`  | Channel values, by channel and version                                                                    |
| `checkpoint_writes` | Pending writes, by checkpoint, task and index                                                             |

Check constraints keep a row's columns consistent with its status, such as `ended_at` being set exactly when a run ended. A unique partial index lets a thread have only one `pending` or `running` run.

## A run's life

A run is `queued`, then `pending` once it is the thread's active run, then `running` once a worker acquires it. It ends as `success`, `error`, `interrupted` or `cancelled`. A timeout is an `error` with `error_code` `timeout`.

`CreateRun` places a new run by its thread's status and the run's `multitask_strategy`:

- On an idle thread the run starts at once.
- On a busy thread, `reject` is refused with `THREAD_NOT_IDLE`, and `enqueue` and `steer` wait in the queue. `interrupt` waits too and replaces the active run: a `pending` one is cancelled as `superseded` and a `running` one is asked to stop.
- A run with `yields` is one no person asked for. A person's run replaces an active run that yields, the same way as `interrupt`, except that a run that yields goes back to the queue instead of ending: a pending one at once, a running one when its worker stops, unless it was cancelled before that. Runs that yield only use `reject` or `enqueue`.
- A thread is `interrupted` when its last run ended waiting for an answer. A run whose `interrupted_by` names that run is the answer and starts at once. A person's new run starts at once too and replaces the pause. Runs that yield wait until the pause ends, and so do runs that were queued before it. `ReleaseThread` ends the pause without an answer.

The queue order is `interrupt` runs first, then runs that don't yield, then the oldest. `SendRunNow` turns a queued run into an `interrupt` run. `CancelRun` ends a queued or pending run at once and asks a running run to stop.

Every path that ends a run calls `services::queue::end`: it sets the status, `ended_at` and `end_due_at`, sends `ended_runs` and `run_events`, and, when the run was the thread's active run, starts the next queued run or keeps the pause. Each change locks the thread row first and the run rows after it, then re-checks the run's status, so concurrent calls from any replica are safe.

## Dispatch

A worker opens `WorkerService.Dispatch`, a stream both ways, and sends `AcquireRun` with the graphs it runs. The runtime waits for the oldest pending run of those graphs, marks it `running`, adds one to its `attempt` and sends `RunAcquired` with the run and its input. `resuming` says the thread's latest checkpoint was written by this run, so the worker resumes from it. On a later attempt, `steered` repeats the inputs the run took from steer runs. A worker that sends `StopWaiting` before it gets a run gets `WaitingStopped`.

The run is now leased to the worker: no other worker gets it until the worker releases it or its lease runs out. Meanwhile the worker sends:

| Message                      | What the runtime does                                                                                                                                                                                                                               |
| ---------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `PublishEvents`              | Buffers the events and writes them once `streams.batch_size` events or `streams.batch_bytes` bytes wait, or `streams.batch_linger` after the first                                                                                                  |
| `PutCheckpoint`, `PutWrites` | Writes the buffered events and the checkpoint in one transaction, then answers `CheckpointSaved` or `WritesSaved`                                                                                                                                   |
| `TakeSteers`                 | Writes the buffered events, ends the thread's queued `steer` runs as `cancelled` with `cancel_reason` `taken` and `taken_by` set, and answers `SteersTaken` with their inputs, oldest first. A run asked to stop takes none, so they start after it |
| `ReleaseRun` with `Finish`   | Writes the buffered events, ends the run with the status, result or error given, and answers `RunReleased`                                                                                                                                          |
| `ReleaseRun` with `Requeue`  | Writes the buffered events, hands the run back as `pending` and counts a drain, and answers `RunReleased`                                                                                                                                           |
| `ReleaseRun` with `Retry`    | Writes the buffered events, hands the run back as `pending`, which costs it an attempt, and answers `RunReleased`                                                                                                                                   |

Every write first checks, under a row lock, that the run is still `running` at the lease's attempt. When it is not, the worker gets `RunLost` and the write is dropped.

The runtime sends `CancelRequested` with the reason when the run is asked to stop. The worker answers with `Finish` as `cancelled`, which it may send only after a `CancelRequested`. A `Requeue` or `Retry` after a `CancelRequested` ends the run as `cancelled` too, and so does a worker that has not released the run `leases.cancel_grace` after the `CancelRequested`.

A worker whose stream ends, or that sends a message the runtime refuses, gives the run back as `pending`; that costs the run an attempt, as a `Retry` does. A run ends as `error` with `error_code` `attempts_exhausted` once it used `leases.max_attempts` attempts on lost leases and retries, and with `drains_exhausted` once it was handed back `leases.max_drains` times. The runtime knows nothing of which errors are worth a retry: the worker decides.

Each process renews all the leases it holds in one statement every `leases.heartbeat`, starting once a lease's claim has committed. A lease whose run is no longer `running` at its attempt gets `RunLost`, and one whose run has a cancel reason gets `CancelRequested`. When no renewal succeeds for `leases.dead_after` minus `leases.heartbeat`, the process drops every lease it holds, tells their workers `RunLost`, and hands the runs back as soon as the database answers again. That way a run is never on two workers at once.

The sweep runs every `leases.sweep_interval` in every process. It hands back runs whose heartbeat is older than `leases.dead_after`, removes deleted threads whose runs have no unacknowledged end, and deletes the events of runs that ended more than `streams.events_retention` ago. Each of the three runs even when another fails. A process remembers up to when it deleted events, so after its first sweep it reads only the runs that passed the retention since its last one. Partial indexes on `runs.ended_at` and on deleted threads keep each step from reading whole tables.

## Run streams

`StreamRun` sends a `Status` frame first, with the run's status, attempt and last event id, then every event after `after_event_id` in order. It follows the run live and sends `Status` again whenever the status or attempt changes. When the run has ended and its events are sent, it sends `End` with the run and closes. `events_pruned` in `End` says the run ended more than `streams.events_retention` ago, so the sweep deletes or already deleted its events. The stream wakes on events written in the same process, on `run_events` notices, and every `streams.poll_interval`.

## Ended runs

A run's end is delivered like a message of a [Pub/Sub pull subscription](https://cloud.google.com/pubsub/docs/pull): a run that ends gets `end_due_at = now()`. `WorkerService.PullEndedRuns` hands out up to `limit` such runs of the given graphs, oldest first, and pushes their `end_due_at` back by `worker.ack_deadline`, so a harness that dies before handling one gets it again later. It waits up to `wait` for an `ended_runs` notice when none are due. Its response carries the deadline as `ack_deadline`. `AcknowledgeEndedRuns` clears `end_due_at` once the harness handled them.

`DeleteThread` cancels the thread's runs, deletes its events and checkpoints, and marks it `deleted`. The row and its runs are removed once none of its runs has an unacknowledged end, at once when that is already true, otherwise by the `AcknowledgeEndedRuns` of its last run.

## Checkpoints

`CheckpointService` stores LangGraph-style checkpoints: checkpoint tuples, their pending writes and each channel's history. A handler for another framework doesn't need it; it can keep its own state and use only the runs, threads and dispatch.

It stores what LangGraph's Postgres checkpointer stores, in the same three tables, with two changes. Every channel value is a row of `checkpoint_blobs`; no value is kept inside the checkpoint. And `seq` orders checkpoints, instead of their ids.

A write through `PutCheckpoint` or `PutWrites` is refused with `THREAD_NOT_IDLE` while a run holds the thread. A run writes its checkpoints through its dispatch stream.

`GetDeltaChannelHistory` rebuilds a delta channel: it walks back from the checkpoint's parent to the nearest checkpoint with a stored value of the channel, and returns that value as the seed with every write to the channel since, oldest checkpoint first. It reads the walk a page of 1024 checkpoints at a time. It is ported from `langgraph-checkpoint-postgres`; see the README's attribution.

## Signals

One `LISTEN` connection per process hears `<schema>.run_pending`, `run_cancels`, `run_events` and `ended_runs`, and passes each notice to every waiting call. When the connection drops and comes back, waiting calls are told they may have missed notices and read the tables again, and they read them every `streams.poll_interval` anyway.

## Start and stop

On start the runtime refuses to serve if an embedded migration is missing from the database or differs from the one applied. A database ahead of the binary is fine. It removes a stale socket file only if it is a socket, binds the socket with mode `0600`, and serves.

With `server.exit_with_parent`, the default, it ignores SIGINT and SIGTERM and stops when its stdin closes, which happens when the harness exits. Without it, it stops on SIGINT or SIGTERM. When it stops it reports `NOT_SERVING`, answers waiting `PullEndedRuns` calls with nothing, sends `WaitingStopped` to workers waiting for a run, gives back the runs it leased and tells their workers `RunLost`, ends `StreamRun` calls with `UNAVAILABLE`, waits up to `server.shutdown_timeout` for calls in flight, closes the pool and removes the socket.

## The Python package

`agent_runtime` is how a harness uses the runtime. `runtime.py` holds `AgentRuntime`, and the root `__init__.py` re-exports the public API. `client/` wraps `RunService` and `ThreadService` in `RunsClient` and `ThreadsClient`. `worker/` holds `Worker`, which keeps `concurrency` slots and drains them, with a file for each part of its work: `dispatch.py` holds `Dispatch`, one stream and its messages; `context.py` and `handler.py` hold `RunContext` and `RunHandler`, which a harness writes its handlers with, and `current_run`, which reads the running attempt's context from a `ContextVar`; `execution.py` runs a run's handler and picks its outcome; `ended_runs.py` calls `on_end`. `process/` finds the binary, starts it and stops it. `rpc/` opens the channel, adds the trace context to calls, and turns refused calls into this package's errors. `langgraph/` holds the checkpointer, `run_graph` and `SteerMiddleware`, a LangChain `AgentMiddleware` that adds the messages of the thread's queued `steer` runs before each model call, read from each run's input with the function the harness gives it, and sends the custom event `messages_steered` with their run ids. It is the only place that imports LangGraph or LangChain: they come with the optional `agent-runtime[langgraph]` extra, so the rest of the package runs without them, which a test checks. A refused call raises the error named by its reason, such as `ThreadNotIdle` for `THREAD_NOT_IDLE`; any other failure raises grpcio's `AioRpcError`.

`AgentRuntime.start(settings)` finds the `agent-runtime` binary next to the Python it runs in and starts it with `serve`. The settings and the socket, in a private temporary directory, go in `AGENT_RUNTIME_` variables, never in its arguments. It copies the runtime's log lines to its own stderr, checks `Health` every 100 ms until `SERVING`, and opens one channel. When the block ends it closes the runtime's stdin and waits `stop_timeout` before it kills it. When the runtime dies first, the block is cancelled and `RuntimeExited` is raised.

`runtime.worker(handlers, on_end=...)` opens `concurrency` dispatch streams, one run each, and a loop for ended runs. Each stream runs its run's handler in its own task, with a `RunContext` that gives the run and its input, `emit`, `take_steers` and `draining`. Calls queue their messages, and one writer task per stream writes them in order, so a cancelled caller never cuts the stream; a full queue makes callers wait. A task reading the stream answers `save` and `take_steers` in order. The handler's end becomes the outcome in the `ReleaseRun` the worker sends:

| The handler                                     | The outcome                                                                  |
| ----------------------------------------------- | ---------------------------------------------------------------------------- |
| Returns bytes or `None`                         | `Finish` as `success`, with the bytes as result                              |
| Raises `RunInterrupted`                         | `Finish` as `interrupted`                                                    |
| Raises `RunFailed(code, message)`               | `Finish` as `error` with that code and message                               |
| Raises `RunDrained`                             | `Requeue`                                                                    |
| Runs past `RunHandler.timeout`                  | `Finish` as `error` with code `timeout`                                      |
| Raises an error listed in `RunHandler.retry_on` | `Retry`; the exception is logged as a warning                                |
| Raises anything else                            | `Finish` as `error` with code `unhandled`; the exception is logged, not sent |
| Is cancelled after a `CancelRequested`          | `Finish` as `cancelled`                                                      |
| Is cancelled after `RunLost` or a broken stream | Nothing                                                                      |

When the block ends the worker sets `draining`, asks waiting streams to stop, requeues a run that arrives anyway, and waits `shutdown_grace` for the running handlers before it cancels them. The loop for ended runs calls `PullEndedRuns` for the served graphs, acknowledges the ended runs at once when the worker has no `on_end`, and otherwise runs `on_end` under a timeout of 0.8 times `worker.ack_deadline`, at most `end_concurrency` at a time, acknowledging the run when it succeeds. It stops after the runs have drained.

`GrpcCheckpointer` stores every channel value as a blob. Inside a run, it saves on the run's own thread through that run's dispatch stream, and raises `RunLost` once the run is lost. Any other save calls `PutCheckpoint` or `PutWrites`. Its sync methods run on the runtime's event loop from other threads. `run_graph` runs a graph on the run's thread with `thread_id` and `run_id` in its config. It resumes from the checkpoint when `resuming`, and gives only the final state when that checkpoint has nothing left to run. It raises `RunDrained` at the first top-level checkpoint after `draining` is set, and raises `RunInterrupted` when the graph stops at an interrupt.
