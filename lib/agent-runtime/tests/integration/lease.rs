use std::time::Duration;

use agent_runtime::proto::{
    run::v1::{CancelRunRequest, CreateRunRequest, MultitaskStrategy, RunStatus},
    thread::v1::ThreadStatus,
    worker::v1::{
        AcquireRun, Finish, PublishEvents, ReleaseRun, Requeue, Retry, StopWaiting,
        dispatch_request, dispatch_response, release_run,
    },
};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tonic::Code;

use crate::common::{GRAPH, Lessee, Runtime, event, finish, id, new_run, release};

fn run_of(graph_id: &str) -> CreateRunRequest {
    CreateRunRequest {
        graph_id: graph_id.into(),
        ..new_run(&id(), MultitaskStrategy::Enqueue)
    }
}

#[sqlx::test(migrations = false)]
async fn a_worker_leases_a_pending_run_and_finishes_it(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    let created = runtime
        .create(CreateRunRequest {
            input: b"hello".to_vec(),
            ..new_run(&thread_id, MultitaskStrategy::Enqueue)
        })
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    let acquired = worker.acquired().await;
    let run = acquired.run.unwrap();

    assert_eq!(run.run_id, created.run_id);
    assert_eq!(run.status(), RunStatus::Running);
    assert_eq!(run.attempt, 1);
    assert!(run.started_at.is_some());
    assert_eq!(acquired.input, b"hello");
    assert!(!acquired.resuming);
    assert_eq!(acquired.steered, Vec::new());

    worker
        .send(release(release_run::Outcome::Finish(Finish {
            status: RunStatus::Success.into(),
            result: Some(b"reply".to_vec()),
            ..Finish::default()
        })))
        .await;

    let released = worker.released().await;

    assert_eq!(released.status(), RunStatus::Success);
    assert_eq!(released.result.as_deref(), Some(&b"reply"[..]));
    assert!(released.ended_at.is_some());
    assert_eq!(worker.next().await.unwrap(), None);
    assert_eq!(
        runtime.thread(&thread_id).await.status(),
        ThreadStatus::Idle
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_waiting_worker_is_handed_the_next_run_of_its_graphs(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let mut worker = Lessee::acquire(&runtime).await;

    runtime.create(run_of("other")).await.unwrap();

    assert!(worker.quiet(Duration::from_millis(300)).await);

    let created = runtime.create(run_of(GRAPH)).await.unwrap();

    assert_eq!(worker.acquired().await.run.unwrap().run_id, created.run_id);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_worker_that_stops_waiting_ends_the_stream(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let mut worker = Lessee::acquire(&runtime).await;

    worker
        .send(dispatch_request::Message::StopWaiting(StopWaiting {}))
        .await;

    assert!(matches!(
        worker.message().await,
        dispatch_response::Message::WaitingStopped(_)
    ));
    assert_eq!(worker.next().await.unwrap(), None);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_dispatch_stream_must_start_with_acquire_run_naming_a_graph(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;

    for first in [
        dispatch_request::Message::AcquireRun(AcquireRun { graph_ids: vec![] }),
        dispatch_request::Message::PublishEvents(PublishEvents {
            events: vec![event("early")],
        }),
        release(release_run::Outcome::Requeue(Requeue {})),
    ] {
        let mut worker = Lessee::open(&runtime, first.clone()).await;

        let refused = worker.next().await.unwrap_err();

        assert_eq!(refused.code(), Code::InvalidArgument, "{first:?}");
    }

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_requeue_hands_the_run_back_as_a_drain(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let created = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut first = Lessee::acquire(&runtime).await;
    first.acquired().await;
    first
        .send(release(release_run::Outcome::Requeue(Requeue {})))
        .await;

    let requeued = first.released().await;

    assert_eq!(requeued.status(), RunStatus::Pending);
    assert_eq!((requeued.attempt, requeued.drains), (1, 1));

    let mut second = Lessee::acquire(&runtime).await;
    let run = second.acquired().await.run.unwrap();

    assert_eq!(run.run_id, created.run_id);
    assert_eq!((run.attempt, run.drains), (2, 1));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_run_handed_back_too_often_ends_in_error(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start_with(options, |config| config.leases.max_drains = 1).await;
    runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut first = Lessee::acquire(&runtime).await;
    first.acquired().await;
    first
        .send(release(release_run::Outcome::Requeue(Requeue {})))
        .await;
    first.released().await;

    let mut second = Lessee::acquire(&runtime).await;
    second.acquired().await;
    second
        .send(release(release_run::Outcome::Requeue(Requeue {})))
        .await;

    let exhausted = second.released().await;

    assert_eq!(exhausted.status(), RunStatus::Error);
    assert_eq!(exhausted.error_code.as_deref(), Some("drains_exhausted"));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_retry_costs_the_run_an_attempt_until_the_attempts_run_out(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    let created = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    for attempt in 1..=2 {
        let mut worker = Lessee::acquire(&runtime).await;
        let run = worker.acquired().await.run.unwrap();

        assert_eq!((run.run_id, run.attempt), (created.run_id.clone(), attempt));

        worker
            .send(release(release_run::Outcome::Retry(Retry {})))
            .await;

        let retried = worker.released().await;

        assert_eq!(retried.status(), RunStatus::Pending);
        assert_eq!((retried.attempt, retried.drains), (attempt, 0));
    }

    let mut last = Lessee::acquire(&runtime).await;

    assert_eq!(last.acquired().await.run.unwrap().attempt, 3);

    last.send(release(release_run::Outcome::Retry(Retry {})))
        .await;

    let exhausted = last.released().await;

    assert_eq!(exhausted.status(), RunStatus::Error);
    assert_eq!(exhausted.error_code.as_deref(), Some("attempts_exhausted"));
    assert_eq!(exhausted.error.as_deref(), Some("the run failed 3 times"));
    assert_eq!(
        runtime.thread(&thread_id).await.status(),
        ThreadStatus::Idle
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_worker_that_goes_away_costs_the_run_an_attempt(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    let created = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    for attempt in 1..=2 {
        let mut worker = Lessee::acquire(&runtime).await;
        worker.acquired().await;
        drop(worker);

        let abandoned = runtime
            .wait_for_status(&created.run_id, RunStatus::Pending)
            .await;

        assert_eq!((abandoned.attempt, abandoned.drains), (attempt, 0));
    }

    let mut last = Lessee::acquire(&runtime).await;
    last.acquired().await;
    drop(last);

    let exhausted = runtime
        .wait_for_status(&created.run_id, RunStatus::Error)
        .await;

    assert_eq!(exhausted.error_code.as_deref(), Some("attempts_exhausted"));
    assert_eq!(
        runtime.thread(&thread_id).await.status(),
        ThreadStatus::Idle
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_bad_release_is_refused_and_costs_the_run_an_attempt(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;

    for bad in [
        dispatch_request::Message::ReleaseRun(ReleaseRun { outcome: None }),
        finish(RunStatus::Unspecified),
        finish(RunStatus::Running),
        finish(RunStatus::Cancelled),
        release(release_run::Outcome::Finish(Finish {
            status: RunStatus::Error.into(),
            error_code: Some("attempts_exhausted".into()),
            ..Finish::default()
        })),
        dispatch_request::Message::AcquireRun(AcquireRun {
            graph_ids: vec![GRAPH.into()],
        }),
    ] {
        let created = runtime
            .create(new_run(&id(), MultitaskStrategy::Enqueue))
            .await
            .unwrap();

        let mut worker = Lessee::acquire(&runtime).await;
        worker.acquired().await;
        worker.send(bad.clone()).await;

        assert_eq!(
            worker.next().await.unwrap_err().code(),
            Code::InvalidArgument,
            "{bad:?}"
        );

        let abandoned = runtime
            .wait_for_status(&created.run_id, RunStatus::Pending)
            .await;

        assert_eq!(abandoned.attempt, 1, "{bad:?}");

        runtime
            .runs
            .clone()
            .cancel_run(CancelRunRequest {
                run_id: created.run_id,
                queued_only: false,
            })
            .await
            .unwrap();
    }

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn an_interrupted_finish_pauses_the_thread_until_it_is_answered(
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
    let asking = worker.acquired().await.run.unwrap();
    let paused = worker.finish(RunStatus::Interrupted).await;

    assert_eq!(paused.status(), RunStatus::Interrupted);

    let thread = runtime.thread(&thread_id).await;

    assert_eq!(thread.status(), ThreadStatus::Interrupted);
    assert_eq!(thread.interrupted_by, Some(asking.run_id.clone()));

    let answer = runtime
        .create(CreateRunRequest {
            interrupted_by: Some(asking.run_id),
            ..new_run(&thread_id, MultitaskStrategy::Enqueue)
        })
        .await
        .unwrap();

    let mut answering = Lessee::acquire(&runtime).await;

    assert_eq!(
        answering.acquired().await.run.unwrap().run_id,
        answer.run_id
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn stopping_the_runtime_stops_waiting_workers_and_takes_back_leases(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options.clone()).await;
    let created = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut holding = Lessee::acquire(&runtime).await;
    holding.acquired().await;
    let mut waiting = Lessee::acquire(&runtime).await;

    let ((lost, stopped), ()) = tokio::join!(
        async { (holding.message().await, waiting.message().await) },
        runtime.stop()
    );

    assert!(matches!(lost, dispatch_response::Message::RunLost(_)));
    assert!(matches!(
        stopped,
        dispatch_response::Message::WaitingStopped(_)
    ));

    let restarted = Runtime::start(options).await;
    let run = restarted.run(&created.run_id).await;

    assert_eq!(run.status(), RunStatus::Pending);
    assert_eq!((run.attempt, run.drains), (1, 0));

    restarted.stop().await;
}
