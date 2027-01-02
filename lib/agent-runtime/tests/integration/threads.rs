use agent_runtime::proto::{
    run::v1::{CancelReason, MultitaskStrategy, RunStatus},
    thread::v1::{CancelThreadRequest, DeleteThreadRequest, GetThreadRequest, ThreadStatus},
};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tonic::Code;

use crate::common::{Runtime, id, new_run, reason};

#[sqlx::test(migrations = false)]
async fn an_unknown_thread_is_not_found(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;

    let missing = runtime
        .threads
        .clone()
        .get_thread(GetThreadRequest { thread_id: id() })
        .await
        .unwrap_err();

    assert_eq!(
        reason(&missing),
        (Code::NotFound, "THREAD_NOT_FOUND".into())
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn cancelling_a_thread_ends_its_waiting_runs_and_stops_the_running_one(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let running = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();
    let queued = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    runtime.mark_running(&running.run_id).await;

    let thread = runtime
        .threads
        .clone()
        .cancel_thread(CancelThreadRequest {
            thread_id: thread_id.clone(),
        })
        .await
        .unwrap()
        .into_inner()
        .thread
        .unwrap();

    let running = runtime.run(&running.run_id).await;
    let queued = runtime.run(&queued.run_id).await;

    assert_eq!(thread.status(), ThreadStatus::Busy);
    assert_eq!(running.status(), RunStatus::Running);
    assert_eq!(running.cancel_reason(), CancelReason::Requested);
    assert_eq!(queued.status(), RunStatus::Cancelled);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn cancelling_a_thread_with_a_pending_run_leaves_it_idle(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let pending = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();
    let queued = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let thread = runtime
        .threads
        .clone()
        .cancel_thread(CancelThreadRequest {
            thread_id: thread_id.clone(),
        })
        .await
        .unwrap()
        .into_inner()
        .thread
        .unwrap();

    assert_eq!(thread.status(), ThreadStatus::Idle);
    assert_eq!(
        runtime.run(&pending.run_id).await.status(),
        RunStatus::Cancelled
    );
    assert_eq!(
        runtime.run(&queued.run_id).await.status(),
        RunStatus::Cancelled
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_deleted_thread_is_gone_and_its_runs_end(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let running = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();
    runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    runtime.mark_running(&running.run_id).await;

    let delete = || DeleteThreadRequest {
        thread_id: thread_id.clone(),
    };

    runtime
        .threads
        .clone()
        .delete_thread(delete())
        .await
        .unwrap();
    runtime
        .threads
        .clone()
        .delete_thread(delete())
        .await
        .unwrap();

    let missing = runtime
        .threads
        .clone()
        .get_thread(GetThreadRequest {
            thread_id: thread_id.clone(),
        })
        .await
        .unwrap_err();

    let refused = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap_err();

    let unended: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM runs WHERE thread_id = $1::uuid \
         AND (status <> 'cancelled' OR end_due_at IS NULL)",
    )
    .bind(&thread_id)
    .fetch_one(&runtime.pool)
    .await
    .unwrap();

    assert_eq!(
        reason(&missing),
        (Code::NotFound, "THREAD_NOT_FOUND".into())
    );
    assert_eq!(
        reason(&refused),
        (Code::NotFound, "THREAD_NOT_FOUND".into())
    );
    assert_eq!(unended, 0);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_deleted_thread_with_no_end_notices_is_purged_at_once(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    sqlx::query(
        "UPDATE runs SET status = 'success', attempt = 1, started_at = now(), ended_at = now()",
    )
    .execute(&runtime.pool)
    .await
    .unwrap();

    sqlx::query("UPDATE threads SET status = 'idle'")
        .execute(&runtime.pool)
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

    let threads: i64 = sqlx::query_scalar("SELECT count(*) FROM threads")
        .fetch_one(&runtime.pool)
        .await
        .unwrap();

    assert_eq!(threads, 0);

    runtime.stop().await;
}
