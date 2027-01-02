use agent_runtime::proto::{
    run::v1::{
        CancelReason, CancelRunRequest, CreateRunRequest, MultitaskStrategy, RunStatus, TakenRun,
    },
    worker::v1::{TakeSteers, dispatch_request, dispatch_response},
};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};

use crate::common::{Lessee, Runtime, id, new_run};

fn run_with(thread_id: &str, strategy: MultitaskStrategy, input: &str) -> CreateRunRequest {
    CreateRunRequest {
        input: input.as_bytes().to_vec(),
        ..new_run(thread_id, strategy)
    }
}

async fn take_steers(worker: &mut Lessee) -> Vec<TakenRun> {
    worker
        .send(dispatch_request::Message::TakeSteers(TakeSteers {}))
        .await;

    match worker.message().await {
        dispatch_response::Message::SteersTaken(taken) => taken.runs,
        message => panic!("expected SteersTaken, got {message:?}"),
    }
}

#[sqlx::test(migrations = false)]
async fn a_running_run_takes_the_queued_steer_runs_in_order(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    let running = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;

    let first = runtime
        .create(run_with(&thread_id, MultitaskStrategy::Steer, "first"))
        .await
        .unwrap();
    let queued = runtime
        .create(run_with(&thread_id, MultitaskStrategy::Enqueue, "later"))
        .await
        .unwrap();
    let second = runtime
        .create(run_with(&thread_id, MultitaskStrategy::Steer, "second"))
        .await
        .unwrap();

    let taken = take_steers(&mut worker).await;

    assert_eq!(
        taken,
        vec![
            TakenRun {
                run_id: first.run_id.clone(),
                input: b"first".to_vec(),
            },
            TakenRun {
                run_id: second.run_id.clone(),
                input: b"second".to_vec(),
            },
        ]
    );

    for steer in [&first, &second] {
        let steer = runtime.run(&steer.run_id).await;

        assert_eq!(steer.status(), RunStatus::Cancelled);
        assert_eq!(steer.cancel_reason(), CancelReason::Taken);
        assert_eq!(steer.taken_by.as_deref(), Some(running.run_id.as_str()));
    }

    assert_eq!(
        runtime.run(&queued.run_id).await.status(),
        RunStatus::Queued
    );
    assert_eq!(take_steers(&mut worker).await, Vec::new());

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_resumed_attempt_is_given_the_runs_it_took(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    let running = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut first = Lessee::acquire(&runtime).await;
    first.acquired().await;

    let steer = runtime
        .create(run_with(&thread_id, MultitaskStrategy::Steer, "steer"))
        .await
        .unwrap();

    take_steers(&mut first).await;
    drop(first);

    runtime
        .wait_for_status(&running.run_id, RunStatus::Pending)
        .await;

    let mut second = Lessee::acquire(&runtime).await;
    let acquired = second.acquired().await;

    assert_eq!(acquired.run.unwrap().attempt, 2);
    assert_eq!(
        acquired.steered,
        vec![TakenRun {
            run_id: steer.run_id,
            input: b"steer".to_vec(),
        }]
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_run_asked_to_stop_takes_no_steer_runs(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    let running = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;

    runtime
        .runs
        .clone()
        .cancel_run(CancelRunRequest {
            run_id: running.run_id,
            queued_only: false,
        })
        .await
        .unwrap();

    assert!(matches!(
        worker.message().await,
        dispatch_response::Message::CancelRequested(_)
    ));

    let steer = runtime
        .create(run_with(&thread_id, MultitaskStrategy::Steer, "steer"))
        .await
        .unwrap();

    assert_eq!(take_steers(&mut worker).await, Vec::new());
    assert_eq!(runtime.run(&steer.run_id).await.status(), RunStatus::Queued);

    worker.finish(RunStatus::Cancelled).await;

    assert_eq!(
        runtime.run(&steer.run_id).await.status(),
        RunStatus::Pending
    );

    runtime.stop().await;
}
