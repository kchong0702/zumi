# Agent runtime architecture

The agent runtime keeps the harness's runs in Postgres: which run each thread is on, which runs wait behind it, which ended and still need their end handled, and the LangGraph checkpoints. Each harness process starts one runtime as a child process and calls it over gRPC on a private Unix socket. Every runtime shares one Postgres schema, so harness replicas need no leader and no calls between them. Read this page before you change how the runtime is put together, and [getting started](../development/getting-started.md) to run it.

```mermaid
flowchart LR
  harness[Harness process] -- "gRPC on unix socket" --> runtime
  harness -- "stdin pipe: closes when the harness exits" --> runtime
  subgraph runtime[agent-runtime]
    runs[Runs] --> queue[queue and end procedure]
    threads[Threads] --> queue
    ends[Ends]
    checkpoints[Checkpoints]
    signals[signals: one LISTEN connection]
  end
  queue --> db[(agent_runtime schema)]
  ends --> db
  checkpoints --> db
  db -- "NOTIFY run_pending, run_cancels, run_events, run_ends" --> signals
  signals --> ends
```

## Services

The contract is in `proto/agent_runtime/v1/`. Ids are UUIDs that the caller chooses.

| Service       | Calls                                                                            | What they do                                                                       |
| ------------- | -------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| `Runs`        | `Create`, `Get`, `List`, `Update`, `SendNow`, `Cancel`                           | Add a run to a thread's queue, read and page through runs, and change or stop one  |
| `Threads`     | `Get`, `Cancel`, `Release`, `Delete`                                             | Read a thread, cancel all its runs, lift its pause, or delete it                   |
| `Ends`        | `Take`, `Settle`                                                                 | Hand out the runs whose end the harness has not handled yet, and mark them handled |
| `Checkpoints` | `GetTuple`, `List`, `GetDeltaChannelHistory`, `Put`, `PutWrites`, `DeleteThread` | LangGraph's checkpointer, for reads and for writes made outside a run              |
| `Health`      | `Check`, `Watch`                                                                 | `SERVING` while the runtime takes calls, `NOT_SERVING` once it stops               |

`Worker.Lease`, which hands pending runs to the harness and carries their events and checkpoints, and `Runs.Stream`, which replays and follows a run's events, come in a later change. `Runs.Stream` answers `UNIMPLEMENTED` until then.

A refused call carries a gRPC code and an `ErrorInfo` with the domain `agent-runtime` and one of these reasons:

| Reason                | Code                  | When                                                                                                                                        |
| --------------------- | --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `RUN_NOT_FOUND`       | `NOT_FOUND`           | No run has that id, or its thread was deleted                                                                                               |
| `THREAD_NOT_FOUND`    | `NOT_FOUND`           | No thread has that id, or it was deleted                                                                                                    |
| `RUN_ON_OTHER_THREAD` | `ALREADY_EXISTS`      | The run id is already used on another thread                                                                                                |
| `THREAD_NOT_IDLE`     | `FAILED_PRECONDITION` | A `reject` run on a busy thread, or a checkpoint write while a run holds the thread; the metadata gives `thread_status` and `active_run_id` |
| `THREAD_CHANGED`      | `FAILED_PRECONDITION` | An answer or `Release` names a pause the thread no longer has; the metadata gives `thread_status` and `interrupted_by`                      |
| `RUN_NOT_QUEUED`      | `FAILED_PRECONDITION` | `Update`, `SendNow` or a queued-only `Cancel` on a run that already started                                                                 |

## Tables

| Table               | Holds                                                                                                     |
| ------------------- | --------------------------------------------------------------------------------------------------------- |
| `threads`           | `status` (`idle`, `busy`, `interrupted`, `deleted`) and `interrupted_by`, the run whose pause it waits on |
| `runs`              | Each run's input, status, strategy, attempts, cancel reason, result or error, and `end_due_at`            |
| `run_events`        | The events a run sent, by attempt, written by the worker stream                                           |
| `checkpoints`       | Each checkpoint, with `seq` giving the order it was written in                                            |
| `checkpoint_blobs`  | Channel values, by channel and version                                                                    |
| `checkpoint_writes` | Pending writes, by checkpoint, task and index                                                             |

Check constraints keep a row's columns consistent with its status, such as `ended_at` being set exactly when a run ended. A unique partial index lets a thread have only one `pending` or `running` run.

## A run's life

A run is `queued`, then `pending` once it is the thread's active run, then `running` once a worker leases it. It ends as `success`, `error`, `interrupted` or `cancelled`. A timeout is an `error` with `error_code` `timeout`.

`Create` places a new run by its thread's status and the run's `multitask_strategy`:

- On an idle thread the run starts at once.
- On a busy thread, `reject` is refused with `THREAD_NOT_IDLE`, and `enqueue` and `steer` wait in the queue. `now` waits too and replaces the active run: a `pending` one is cancelled as `superseded` and a `running` one is asked to stop.
- A run with `yields` is one no person asked for. A person's run replaces an active run that yields, the same way as `now`, except that a pending run that yields goes back to the queue instead of ending. Runs that yield only use `reject` or `enqueue`.
- A thread is `interrupted` when its last run ended waiting for an answer. A run whose `interrupted_by` names that run is the answer and starts at once. A person's new run starts at once too and replaces the pause. Runs that yield wait until the pause ends, and so do runs that were queued before it. `Threads.Release` ends the pause without an answer.

The queue order is `now` runs first, then runs that don't yield, then the oldest. `SendNow` turns a queued run into a `now` run. `Cancel` ends a queued or pending run at once and asks a running run to stop.

Every path that ends a run calls `runs::end`: it sets the status, `ended_at` and `end_due_at`, sends `run_ends` and `run_events`, and, when the run was the thread's active run, starts the next queued run or keeps the pause. Each change locks the thread row first and the run rows after it, then re-checks the run's status, so concurrent calls from any replica are safe.

## End notices

A run that ends gets `end_due_at = now()`. `Ends.Take` hands out up to `limit` such runs of the given graphs, oldest first, and pushes their `end_due_at` back by `ends.retry_after`, so a harness that dies before handling one gets it again later. It waits up to `wait` for a `run_ends` notice when none are due. `Ends.Settle` clears `end_due_at` once the harness handled them.

`Threads.Delete` cancels the thread's runs, deletes its events and checkpoints, and marks it `deleted`. The row and its runs are removed once none of its runs has an unsettled end, at once when that is already true, otherwise by the `Settle` of its last run.

## Checkpoints

`Checkpoints` stores what LangGraph's Postgres checkpointer stores, in the same three tables, with two changes. Every channel value is a row of `checkpoint_blobs`; no value is kept inside the checkpoint. And `seq` orders checkpoints, instead of their ids.

A write through `Checkpoints.Put` or `PutWrites` is refused with `THREAD_NOT_IDLE` while a run holds the thread. Runs will write their checkpoints through their lease.

`GetDeltaChannelHistory` rebuilds a delta channel: it walks back from the checkpoint's parent to the nearest checkpoint with a stored value of the channel, and returns that value as the seed with every write to the channel since, oldest checkpoint first. It reads the walk a page of 1024 checkpoints at a time. It is ported from `langgraph-checkpoint-postgres`; see the README's attribution.

## Signals

One `LISTEN` connection per process hears `<schema>.run_pending`, `run_cancels`, `run_events` and `run_ends`, and passes each notice to every waiting call. When the connection drops and comes back, waiting calls are told they may have missed notices and read the tables again, and they read them every `streams.poll_interval` anyway.

## Start and stop

On start the runtime refuses to serve if an embedded migration is missing from the database or differs from the one applied. A database ahead of the binary is fine. It removes a stale socket file only if it is a socket, binds the socket with mode `0600`, and serves.

With `server.exit_with_parent`, the default, it ignores SIGINT and SIGTERM and stops when its stdin closes, which happens when the harness exits. Without it, it stops on SIGINT or SIGTERM. When it stops it reports `NOT_SERVING`, answers waiting `Take` calls with nothing, waits up to `server.shutdown_timeout` for calls in flight, closes the pool and removes the socket.
