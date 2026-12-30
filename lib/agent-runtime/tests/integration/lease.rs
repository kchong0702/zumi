use std::time::Duration;

use agent_runtime::proto::{
    CancelRunRequest, CreateRunRequest, MultitaskStrategy, RunStatus, ThreadStatus,
    lease_request::{self, Acquire, Finish, Requeue, Retry, Stop},
    lease_response,
};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tonic::Code;

use crate::common::{GRAPH, Lessee, Runtime, event, finish, id, new_run};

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
    let leased = worker.leased().await;
    let run = leased.run.unwrap();

    assert_eq!(run.run_id, created.run_id);
    assert_eq!(run.status(), RunStatus::Running);
    assert_eq!(run.attempt, 1);
    assert!(run.started_at.is_some());
    assert_eq!(leased.input, b"hello");
    assert!(!leased.resuming);
    assert_eq!(leased.steered, Vec::new());

    worker
        .send(lease_request::Frame::Finish(Finish {
            status: RunStatus::Success.into(),
            result: Some(b"reply".to_vec()),
            ..Finish::default()
        }))
        .await;

    let done = worker.done().await;

    assert_eq!(done.status(), RunStatus::Success);
    assert_eq!(done.result.as_deref(), Some(&b"reply"[..]));
    assert!(done.ended_at.is_some());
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

    assert_eq!(worker.leased().await.run.unwrap().run_id, created.run_id);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn stop_before_a_lease_ends_the_stream(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let mut worker = Lessee::acquire(&runtime).await;

    worker.send(lease_request::Frame::Stop(Stop {})).await;

    assert!(matches!(
        worker.frame().await,
        lease_response::Frame::Stopped(_)
    ));
    assert_eq!(worker.next().await.unwrap(), None);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_lease_stream_must_start_with_acquire_naming_a_graph(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;

    for first in [
        lease_request::Frame::Acquire(Acquire { graph_ids: vec![] }),
        lease_request::Frame::Events(lease_request::Events {
            events: vec![event("early")],
        }),
        lease_request::Frame::Requeue(Requeue {}),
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
    first.leased().await;
    first.send(lease_request::Frame::Requeue(Requeue {})).await;

    let requeued = first.done().await;

    assert_eq!(requeued.status(), RunStatus::Pending);
    assert_eq!((requeued.attempt, requeued.drains), (1, 1));

    let mut second = Lessee::acquire(&runtime).await;
    let run = second.leased().await.run.unwrap();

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
    first.leased().await;
    first.send(lease_request::Frame::Requeue(Requeue {})).await;
    first.done().await;

    let mut second = Lessee::acquire(&runtime).await;
    second.leased().await;
    second.send(lease_request::Frame::Requeue(Requeue {})).await;

    let exhausted = second.done().await;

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
        let run = worker.leased().await.run.unwrap();

        assert_eq!((run.run_id, run.attempt), (created.run_id.clone(), attempt));

        worker.send(lease_request::Frame::Retry(Retry {})).await;

        let retried = worker.done().await;

        assert_eq!(retried.status(), RunStatus::Pending);
        assert_eq!((retried.attempt, retried.drains), (attempt, 0));
    }

    let mut last = Lessee::acquire(&runtime).await;

    assert_eq!(last.leased().await.run.unwrap().attempt, 3);

    last.send(lease_request::Frame::Retry(Retry {})).await;

    let exhausted = last.done().await;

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
        worker.leased().await;
        drop(worker);

        let abandoned = runtime
            .wait_for_status(&created.run_id, RunStatus::Pending)
            .await;

        assert_eq!((abandoned.attempt, abandoned.drains), (attempt, 0));
    }

    let mut last = Lessee::acquire(&runtime).await;
    last.leased().await;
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
async fn a_bad_finish_is_refused_and_costs_the_run_an_attempt(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;

    for bad in [
        finish(RunStatus::Unspecified),
        finish(RunStatus::Running),
        finish(RunStatus::Cancelled),
        lease_request::Frame::Finish(Finish {
            status: RunStatus::Error.into(),
            error_code: Some("attempts_exhausted".into()),
            ..Finish::default()
        }),
        lease_request::Frame::Acquire(Acquire {
            graph_ids: vec![GRAPH.into()],
        }),
    ] {
        let created = runtime
            .create(new_run(&id(), MultitaskStrategy::Enqueue))
            .await
            .unwrap();

        let mut worker = Lessee::acquire(&runtime).await;
        worker.leased().await;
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
    let asking = worker.leased().await.run.unwrap();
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

    assert_eq!(answering.leased().await.run.unwrap().run_id, answer.run_id);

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
    holding.leased().await;
    let mut waiting = Lessee::acquire(&runtime).await;

    let (frames, ()) = tokio::join!(
        async { (holding.frame().await, waiting.frame().await) },
        runtime.stop()
    );

    assert!(matches!(frames.0, lease_response::Frame::Lost(_)));
    assert!(matches!(frames.1, lease_response::Frame::Stopped(_)));

    let restarted = Runtime::start(options).await;
    let run = restarted.run(&created.run_id).await;

    assert_eq!(run.status(), RunStatus::Pending);
    assert_eq!((run.attempt, run.drains), (1, 0));

    restarted.stop().await;
}
