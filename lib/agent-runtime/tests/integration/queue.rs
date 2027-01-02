use agent_runtime::proto::{
    run::v1::{CancelReason, CancelRunRequest, MultitaskStrategy, RunStatus, SendRunNowRequest},
    thread::v1::{ReleaseThreadRequest, ThreadStatus},
};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tonic::Code;

use crate::common::{Runtime, detail, id, new_run, reason};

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

#[sqlx::test(migrations = false)]
async fn queued_runs_start_in_order_as_each_run_ends(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let first = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();
    let second = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Steer))
        .await
        .unwrap();
    let third = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    assert_eq!(second.status(), RunStatus::Queued);

    cancel(&runtime, &first.run_id).await;

    assert_eq!(
        runtime.run(&second.run_id).await.status(),
        RunStatus::Pending
    );
    assert_eq!(runtime.run(&third.run_id).await.status(), RunStatus::Queued);

    cancel(&runtime, &second.run_id).await;
    cancel(&runtime, &third.run_id).await;

    let thread = runtime.thread(&thread_id).await;

    assert_eq!(thread.status(), ThreadStatus::Idle);
    assert_eq!(thread.active_run_id, None);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn now_replaces_a_run_that_has_not_started(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let pending = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();
    let now = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Interrupt))
        .await
        .unwrap();

    let pending = runtime.run(&pending.run_id).await;

    assert_eq!(pending.status(), RunStatus::Cancelled);
    assert_eq!(pending.cancel_reason(), CancelReason::Superseded);
    assert_eq!(now.status(), RunStatus::Pending);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn now_asks_a_running_run_to_stop_and_waits(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let running = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    runtime.mark_running(&running.run_id).await;

    let now = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Interrupt))
        .await
        .unwrap();

    let running = runtime.run(&running.run_id).await;

    assert_eq!(running.status(), RunStatus::Running);
    assert_eq!(running.cancel_reason(), CancelReason::Superseded);
    assert_eq!(now.status(), RunStatus::Queued);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_persons_run_goes_before_a_run_that_yields(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let mut yielding = new_run(&thread_id, MultitaskStrategy::Enqueue);
    yielding.yields = true;
    let yielding = runtime.create(yielding).await.unwrap();

    let mut behind = new_run(&thread_id, MultitaskStrategy::Enqueue);
    behind.yields = true;
    let behind = runtime.create(behind).await.unwrap();

    let person = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    assert_eq!(behind.status(), RunStatus::Queued);
    assert_eq!(
        runtime.run(&yielding.run_id).await.status(),
        RunStatus::Queued
    );
    assert_eq!(
        runtime.run(&person.run_id).await.status(),
        RunStatus::Pending
    );

    cancel(&runtime, &person.run_id).await;

    assert_eq!(
        runtime.run(&yielding.run_id).await.status(),
        RunStatus::Pending
    );
    assert_eq!(
        runtime.run(&behind.run_id).await.status(),
        RunStatus::Queued
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_running_run_that_yields_is_asked_to_step_aside(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let mut yielding = new_run(&thread_id, MultitaskStrategy::Enqueue);
    yielding.yields = true;
    let yielding = runtime.create(yielding).await.unwrap();

    runtime.mark_running(&yielding.run_id).await;

    let person = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let yielding = runtime.run(&yielding.run_id).await;

    assert_eq!(yielding.status(), RunStatus::Running);
    assert_eq!(yielding.cancel_reason(), CancelReason::Superseded);
    assert_eq!(person.status(), RunStatus::Queued);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn an_answer_to_the_pause_starts_at_once(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let paused = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    runtime.pause(&thread_id, &paused.run_id).await;

    let mut wrong = new_run(&thread_id, MultitaskStrategy::Reject);
    wrong.interrupted_by = Some(id());
    let refused = runtime.create(wrong).await.unwrap_err();

    let mut answer = new_run(&thread_id, MultitaskStrategy::Reject);
    answer.interrupted_by = Some(paused.run_id.clone());
    let answer = runtime.create(answer).await.unwrap();

    let thread = runtime.thread(&thread_id).await;

    assert_eq!(
        reason(&refused),
        (Code::FailedPrecondition, "THREAD_CHANGED".into())
    );
    assert_eq!(detail(&refused, "interrupted_by"), Some(paused.run_id));
    assert_eq!(answer.status(), RunStatus::Pending);
    assert_eq!(thread.status(), ThreadStatus::Busy);
    assert_eq!(thread.interrupted_by, None);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn runs_that_yield_wait_until_the_pause_is_released(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let paused = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    runtime.pause(&thread_id, &paused.run_id).await;

    let mut yielding = new_run(&thread_id, MultitaskStrategy::Enqueue);
    yielding.yields = true;
    let yielding = runtime.create(yielding).await.unwrap();

    let mut rejecting = new_run(&thread_id, MultitaskStrategy::Reject);
    rejecting.yields = true;
    let refused = runtime.create(rejecting).await.unwrap_err();

    let release = |interrupted_by: String| ReleaseThreadRequest {
        thread_id: thread_id.clone(),
        interrupted_by,
    };

    let changed = runtime
        .threads
        .clone()
        .release_thread(release(id()))
        .await
        .unwrap_err();

    assert_eq!(yielding.status(), RunStatus::Queued);
    assert_eq!(
        reason(&refused),
        (Code::FailedPrecondition, "THREAD_NOT_IDLE".into())
    );
    assert_eq!(
        reason(&changed),
        (Code::FailedPrecondition, "THREAD_CHANGED".into())
    );

    let thread = runtime
        .threads
        .clone()
        .release_thread(release(paused.run_id))
        .await
        .unwrap()
        .into_inner()
        .thread
        .unwrap();

    assert_eq!(thread.status(), ThreadStatus::Busy);
    assert_eq!(thread.active_run_id, Some(yielding.run_id));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_persons_new_run_replaces_the_pause(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let paused = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    runtime.pause(&thread_id, &paused.run_id).await;

    let mut yielding = new_run(&thread_id, MultitaskStrategy::Enqueue);
    yielding.yields = true;
    let yielding = runtime.create(yielding).await.unwrap();

    let person = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Reject))
        .await
        .unwrap();

    assert_eq!(person.status(), RunStatus::Pending);
    assert_eq!(runtime.thread(&thread_id).await.interrupted_by, None);

    cancel(&runtime, &person.run_id).await;

    assert_eq!(
        runtime.run(&yielding.run_id).await.status(),
        RunStatus::Pending
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_queued_run_sent_now_starts_over_the_pause(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let active = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();
    let queued = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    runtime.pause(&thread_id, &active.run_id).await;

    let sent = runtime
        .runs
        .clone()
        .send_run_now(SendRunNowRequest {
            run_id: queued.run_id,
        })
        .await
        .unwrap()
        .into_inner()
        .run
        .unwrap();

    assert_eq!(sent.status(), RunStatus::Pending);
    assert_eq!(
        runtime.thread(&thread_id).await.status(),
        ThreadStatus::Busy
    );

    runtime.stop().await;
}
