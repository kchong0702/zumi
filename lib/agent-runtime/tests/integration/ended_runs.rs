use std::time::{Duration, Instant};

use agent_runtime::proto::{
    run::v1::{
        AcknowledgeEndedRunsRequest, CancelRunRequest, MultitaskStrategy, PullEndedRunsRequest,
        Run, RunStatus,
    },
    thread::v1::DeleteThreadRequest,
    worker::v1::lease_request::{self, Finish},
};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tokio::time::sleep;
use tonic::Code;

use crate::common::{GRAPH, Lessee, RETRY_AFTER, Runtime, WAIT, id, new_run};

fn pull(wait: Duration) -> PullEndedRunsRequest {
    PullEndedRunsRequest {
        graph_ids: vec![GRAPH.into()],
        limit: 10,
        wait: Some(wait.try_into().unwrap()),
    }
}

async fn pulled(runtime: &Runtime, wait: Duration) -> Vec<Run> {
    runtime
        .runs
        .clone()
        .pull_ended_runs(pull(wait))
        .await
        .unwrap()
        .into_inner()
        .runs
}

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
async fn an_ended_run_is_handed_out_until_it_is_acknowledged(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let run = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    cancel(&runtime, &run.run_id).await;

    let first = pulled(&runtime, Duration::ZERO).await;
    let hidden = pulled(&runtime, Duration::ZERO).await;

    sleep(RETRY_AFTER).await;

    let again = pulled(&runtime, Duration::ZERO).await;

    runtime
        .runs
        .clone()
        .acknowledge_ended_runs(AcknowledgeEndedRunsRequest {
            run_ids: vec![run.run_id.clone()],
        })
        .await
        .unwrap();

    sleep(RETRY_AFTER).await;

    let acknowledged = pulled(&runtime, Duration::ZERO).await;

    assert_eq!(first.len(), 1);
    assert_eq!(first[0].run_id, run.run_id);
    assert_eq!(first[0].status(), RunStatus::Cancelled);
    assert_eq!(hidden, []);
    assert_eq!(again.len(), 1);
    assert_eq!(acknowledged, []);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_waiting_pull_returns_when_a_run_ends(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let run = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut runs = runtime.runs.clone();
    let started = Instant::now();
    let waiting = tokio::spawn(async move { runs.pull_ended_runs(pull(WAIT)).await });

    sleep(Duration::from_millis(100)).await;
    cancel(&runtime, &run.run_id).await;

    let runs = waiting.await.unwrap().unwrap().into_inner().runs;

    assert_eq!(runs.len(), 1);
    assert!(started.elapsed() < WAIT);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_pull_with_nothing_ended_returns_empty_after_its_wait(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let started = Instant::now();

    let runs = pulled(&runtime, Duration::from_millis(300)).await;

    assert_eq!(runs, []);
    assert!(started.elapsed() >= Duration::from_millis(300));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_pull_needs_graphs_and_a_limit(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;

    let no_graphs = PullEndedRunsRequest {
        graph_ids: Vec::new(),
        ..pull(Duration::ZERO)
    };
    let no_limit = PullEndedRunsRequest {
        limit: 0,
        ..pull(Duration::ZERO)
    };

    for request in [no_graphs, no_limit] {
        let refused = runtime
            .runs
            .clone()
            .pull_ended_runs(request)
            .await
            .unwrap_err();

        assert_eq!(refused.code(), Code::InvalidArgument);
    }

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn acknowledging_the_last_end_of_a_deleted_thread_purges_it(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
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

    let ended = pulled(&runtime, Duration::ZERO).await;

    runtime
        .runs
        .clone()
        .acknowledge_ended_runs(AcknowledgeEndedRunsRequest {
            run_ids: ended.iter().map(|run| run.run_id.clone()).collect(),
        })
        .await
        .unwrap();

    let threads: i64 = sqlx::query_scalar("SELECT count(*) FROM threads")
        .fetch_one(&runtime.pool)
        .await
        .unwrap();

    assert_eq!(ended.len(), 1);
    assert_eq!(threads, 0);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_run_its_worker_finished_is_handed_out_with_its_result(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let run = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.leased().await;
    worker
        .send(lease_request::Frame::Finish(Finish {
            status: RunStatus::Error.into(),
            error_code: Some("daily_limit".into()),
            error: Some("the daily limit was reached".into()),
            result: Some(b"refusal".to_vec()),
        }))
        .await;
    worker.done().await;

    let ended = pulled(&runtime, WAIT).await;

    assert_eq!(ended.len(), 1);
    assert_eq!(ended[0].run_id, run.run_id);
    assert_eq!(ended[0].status(), RunStatus::Error);
    assert_eq!(ended[0].error_code.as_deref(), Some("daily_limit"));
    assert_eq!(ended[0].result.as_deref(), Some(&b"refusal"[..]));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_run_the_runtime_ended_itself_is_handed_out(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start_with(options, |config| config.leases.max_attempts = 1).await;
    let run = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.leased().await;
    drop(worker);

    let ended = pulled(&runtime, WAIT).await;

    assert_eq!(ended.len(), 1);
    assert_eq!(ended[0].run_id, run.run_id);
    assert_eq!(ended[0].error_code.as_deref(), Some("attempts_exhausted"));

    runtime.stop().await;
}
