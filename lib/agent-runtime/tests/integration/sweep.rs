use std::time::Duration;

use agent_runtime::proto::{
    run::v1::{CancelReason, CancelRunRequest, MultitaskStrategy, RunStatus, stream_run_response},
    thread::v1::{DeleteThreadRequest, ThreadStatus},
};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tokio::time::sleep;

use crate::common::{Lessee, Runtime, id, new_run};

async fn expire(runtime: &Runtime, run_id: &str, attempt: i32, cancel_reason: Option<&str>) {
    sqlx::query(
        "UPDATE runs SET status = 'running', attempt = $2, started_at = now(), \
         heartbeat_at = now() - interval '1 hour', cancel_reason = $3 WHERE id = $1::uuid",
    )
    .bind(run_id)
    .bind(attempt)
    .bind(cancel_reason)
    .execute(&runtime.pool)
    .await
    .unwrap();
}

#[sqlx::test(migrations = false)]
async fn a_run_whose_lease_expired_goes_back_to_pending(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let created = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    expire(&runtime, &created.run_id, 1, None).await;

    let swept = runtime
        .wait_for_status(&created.run_id, RunStatus::Pending)
        .await;

    assert_eq!((swept.attempt, swept.drains), (1, 0));

    let mut worker = Lessee::acquire(&runtime).await;

    assert_eq!(worker.acquired().await.run.unwrap().attempt, 2);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_run_that_keeps_losing_its_lease_ends_in_error(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    let created = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    expire(&runtime, &created.run_id, 3, None).await;

    let failed = runtime
        .wait_for_status(&created.run_id, RunStatus::Error)
        .await;

    assert_eq!(failed.error_code.as_deref(), Some("attempts_exhausted"));
    assert_eq!(
        runtime.thread(&thread_id).await.status(),
        ThreadStatus::Idle
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_cancelled_run_whose_worker_died_ends_cancelled(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let created = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    expire(&runtime, &created.run_id, 1, Some("requested")).await;

    let cancelled = runtime
        .wait_for_status(&created.run_id, RunStatus::Cancelled)
        .await;

    assert_eq!(cancelled.cancel_reason(), CancelReason::Requested);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn events_past_their_retention_are_deleted(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start_with(options, |config| {
        config.streams.events_retention = Duration::from_millis(300);
    })
    .await;
    let created = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;
    worker.send_events(&["old"]).await;
    worker.finish(RunStatus::Success).await;

    let mut stored = 1;

    for _ in 0..250 {
        stored =
            sqlx::query_scalar::<_, i64>("SELECT count(*) FROM run_events WHERE run_id = $1::uuid")
                .bind(&created.run_id)
                .fetch_one(&runtime.pool)
                .await
                .unwrap();

        if stored == 0 {
            break;
        }

        sleep(Duration::from_millis(20)).await;
    }

    assert_eq!(stored, 0);

    let frames = runtime.stream_to_end(&created.run_id, 0).await;

    assert!(matches!(
        frames.as_slice(),
        [
            stream_run_response::Frame::Status(_),
            stream_run_response::Frame::End(stream_run_response::End {
                events_pruned: true,
                ..
            })
        ]
    ));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_deleted_thread_left_behind_is_purged(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    let created = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    runtime
        .runs
        .clone()
        .cancel_run(CancelRunRequest {
            run_id: created.run_id,
            queued_only: false,
        })
        .await
        .unwrap();
    runtime
        .threads
        .clone()
        .delete_thread(DeleteThreadRequest {
            thread_id: thread_id.clone(),
        })
        .await
        .unwrap();

    sqlx::query("UPDATE runs SET end_due_at = NULL WHERE thread_id = $1::uuid")
        .bind(&thread_id)
        .execute(&runtime.pool)
        .await
        .unwrap();

    let mut threads = 1;

    for _ in 0..250 {
        threads = sqlx::query_scalar::<_, i64>("SELECT count(*) FROM threads WHERE id = $1::uuid")
            .bind(&thread_id)
            .fetch_one(&runtime.pool)
            .await
            .unwrap();

        if threads == 0 {
            break;
        }

        sleep(Duration::from_millis(20)).await;
    }

    assert_eq!(threads, 0);

    runtime.stop().await;
}
