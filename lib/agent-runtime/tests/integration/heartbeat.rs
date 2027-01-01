use std::time::Duration;

use agent_runtime::proto::{
    run::v1::{CancelReason, MultitaskStrategy, RunStatus},
    worker::v1::dispatch_response,
};
use sqlx::{
    Connection,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use tokio::time::{Instant, sleep};

use crate::common::{Lessee, Runtime, database, id, new_run, wait_for_lock_waits};

#[sqlx::test(migrations = false)]
async fn a_held_lease_outlives_dead_after(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let created = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;

    assert!(worker.quiet(Duration::from_secs(2)).await);

    let run = runtime.run(&created.run_id).await;

    assert_eq!(run.status(), RunStatus::Running);
    assert_eq!(run.attempt, 1);

    assert_eq!(
        worker.finish(RunStatus::Success).await.status(),
        RunStatus::Success
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_lease_whose_run_was_taken_back_is_lost(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let created = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;

    sqlx::query("UPDATE runs SET status = 'pending', heartbeat_at = NULL WHERE id = $1::uuid")
        .bind(&created.run_id)
        .execute(&runtime.pool)
        .await
        .unwrap();

    assert!(matches!(
        worker.message().await,
        dispatch_response::Message::RunLost(_)
    ));

    let run = runtime.run(&created.run_id).await;

    assert_eq!(run.status(), RunStatus::Pending);
    assert_eq!((run.attempt, run.drains), (1, 0));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_cancel_without_a_notice_reaches_the_worker_on_the_next_heartbeat(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let created = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;

    sqlx::query("UPDATE runs SET cancel_reason = 'requested' WHERE id = $1::uuid")
        .bind(&created.run_id)
        .execute(&runtime.pool)
        .await
        .unwrap();

    let dispatch_response::Message::CancelRequested(cancel) = worker.message().await else {
        panic!("expected CancelRequested");
    };

    assert_eq!(cancel.reason(), CancelReason::Requested);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn leases_that_cannot_be_renewed_are_dropped_then_handed_back(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options.clone()).await;
    let created = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;

    let mut blocker = database(&options).await;
    let mut watcher = database(&options).await;
    let mut transaction = blocker.begin().await.unwrap();

    sqlx::query("SELECT 1 FROM runs WHERE id = $1::uuid FOR SHARE")
        .bind(&created.run_id)
        .execute(&mut *transaction)
        .await
        .unwrap();

    let blocked = Instant::now();

    wait_for_lock_waits(&mut watcher, 1).await;

    assert!(matches!(
        worker.message().await,
        dispatch_response::Message::RunLost(_)
    ));
    assert!(blocked.elapsed() < Duration::from_secs(2));
    assert_eq!(
        runtime.run(&created.run_id).await.status(),
        RunStatus::Running
    );

    transaction.rollback().await.unwrap();

    let handed_back = runtime
        .wait_for_status(&created.run_id, RunStatus::Pending)
        .await;

    assert_eq!(handed_back.attempt, 1);
    assert!(handed_back.drains <= 1);

    sleep(Duration::from_millis(100)).await;

    let mut next = Lessee::acquire(&runtime).await;

    assert_eq!(next.acquired().await.run.unwrap().attempt, 2);

    runtime.stop().await;
}
