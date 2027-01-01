use std::time::Duration;

use agent_runtime::proto::{
    run::v1::{
        CancelReason, CancelRunRequest, CreateRunRequest, MultitaskStrategy, Run, RunStatus,
    },
    thread::v1::{CancelThreadRequest, DeleteThreadRequest, ThreadStatus},
    worker::v1::{Requeue, dispatch_response, release_run},
};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};

use crate::common::{Lessee, Runtime, id, new_run, release};

async fn cancel(runtime: &Runtime, run_id: &str) {
    runtime
        .runs
        .clone()
        .cancel_run(CancelRunRequest {
            run_id: run_id.to_owned(),
            queued_only: false,
        })
        .await
        .unwrap();
}

async fn told_to_cancel(worker: &mut Lessee) -> CancelReason {
    match worker.message().await {
        dispatch_response::Message::CancelRequested(cancel) => cancel.reason(),
        message => panic!("expected CancelRequested, got {message:?}"),
    }
}

async fn superseded_while_it_yields(runtime: &Runtime, thread_id: &str) -> (Run, Lessee) {
    let wake = runtime
        .create(CreateRunRequest {
            yields: true,
            ..new_run(thread_id, MultitaskStrategy::Enqueue)
        })
        .await
        .unwrap();

    let mut worker = Lessee::acquire(runtime).await;
    worker.acquired().await;

    runtime
        .create(new_run(thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    assert_eq!(told_to_cancel(&mut worker).await, CancelReason::Superseded);

    (wake, worker)
}

#[sqlx::test(migrations = false)]
async fn cancelling_a_running_run_tells_its_worker(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let created = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;

    cancel(&runtime, &created.run_id).await;

    assert_eq!(told_to_cancel(&mut worker).await, CancelReason::Requested);

    let cancelled = worker.finish(RunStatus::Cancelled).await;

    assert_eq!(cancelled.status(), RunStatus::Cancelled);
    assert_eq!(cancelled.cancel_reason(), CancelReason::Requested);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_worker_that_ignores_a_cancel_loses_the_run_after_the_grace(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    let created = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;

    cancel(&runtime, &created.run_id).await;
    told_to_cancel(&mut worker).await;

    assert!(worker.quiet(Duration::from_millis(500)).await);
    assert!(matches!(
        worker.message().await,
        dispatch_response::Message::RunLost(_)
    ));

    let run = runtime.run(&created.run_id).await;

    assert_eq!(run.status(), RunStatus::Cancelled);
    assert_eq!(run.cancel_reason(), CancelReason::Requested);
    assert_eq!(
        runtime.thread(&thread_id).await.status(),
        ThreadStatus::Idle
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_requeue_after_a_cancel_ends_the_run(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let created = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;

    cancel(&runtime, &created.run_id).await;
    told_to_cancel(&mut worker).await;
    worker
        .send(release(release_run::Outcome::Requeue(Requeue {})))
        .await;

    assert_eq!(worker.released().await.status(), RunStatus::Cancelled);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn deleting_the_thread_takes_the_lease_away(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;

    runtime
        .threads
        .clone()
        .delete_thread(DeleteThreadRequest {
            thread_id: thread_id.clone(),
        })
        .await
        .unwrap();

    assert!(matches!(
        worker.message().await,
        dispatch_response::Message::RunLost(_)
    ));
    assert_eq!(worker.next().await.unwrap(), None);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn now_stops_the_running_run_and_starts_after_it(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;

    let now = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Interrupt))
        .await
        .unwrap();

    assert_eq!(told_to_cancel(&mut worker).await, CancelReason::Superseded);

    let superseded = worker.finish(RunStatus::Cancelled).await;

    assert_eq!(superseded.status(), RunStatus::Cancelled);
    assert_eq!(superseded.cancel_reason(), CancelReason::Superseded);
    assert_eq!(runtime.run(&now.run_id).await.status(), RunStatus::Pending);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_running_run_that_yields_steps_aside_for_a_person_and_runs_after(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    let wake = runtime
        .create(CreateRunRequest {
            yields: true,
            ..new_run(&thread_id, MultitaskStrategy::Enqueue)
        })
        .await
        .unwrap();

    let mut waking = Lessee::acquire(&runtime).await;
    waking.acquired().await;

    let person = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    assert_eq!(told_to_cancel(&mut waking).await, CancelReason::Superseded);

    let stepped_aside = waking.finish(RunStatus::Cancelled).await;

    assert_eq!(stepped_aside.status(), RunStatus::Queued);
    assert_eq!((stepped_aside.attempt, stepped_aside.drains), (1, 1));
    assert_eq!(stepped_aside.cancel_reason, None);

    let mut answering = Lessee::acquire(&runtime).await;

    assert_eq!(
        answering.acquired().await.run.unwrap().run_id,
        person.run_id
    );

    answering.finish(RunStatus::Success).await;

    let mut rewaking = Lessee::acquire(&runtime).await;
    let resumed = rewaking.acquired().await.run.unwrap();

    assert_eq!(resumed.run_id, wake.run_id);
    assert_eq!((resumed.attempt, resumed.drains), (2, 1));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn cancelling_a_superseded_run_that_yields_ends_it(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let (wake, mut worker) = superseded_while_it_yields(&runtime, &id()).await;

    cancel(&runtime, &wake.run_id).await;

    let cancelled = worker.finish(RunStatus::Cancelled).await;

    assert_eq!(cancelled.status(), RunStatus::Cancelled);
    assert_eq!(cancelled.cancel_reason(), CancelReason::Requested);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn cancelling_the_thread_of_a_superseded_run_that_yields_ends_it(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    let (_, mut worker) = superseded_while_it_yields(&runtime, &thread_id).await;

    runtime
        .threads
        .clone()
        .cancel_thread(CancelThreadRequest {
            thread_id: thread_id.clone(),
        })
        .await
        .unwrap();

    let cancelled = worker.finish(RunStatus::Cancelled).await;

    assert_eq!(cancelled.status(), RunStatus::Cancelled);
    assert_eq!(cancelled.cancel_reason(), CancelReason::Requested);
    assert_eq!(
        runtime.thread(&thread_id).await.status(),
        ThreadStatus::Idle
    );

    runtime.stop().await;
}
