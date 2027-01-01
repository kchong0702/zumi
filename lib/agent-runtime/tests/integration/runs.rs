use agent_runtime::proto::{
    run::v1::{
        CancelReason, CancelRunRequest, GetRunRequest, ListRunsRequest, MultitaskStrategy, Run,
        RunStatus, SendRunNowRequest, UpdateRunRequest,
    },
    thread::v1::ThreadStatus,
};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tonic::{Code, Request};

use crate::common::{GRAPH, Runtime, detail, id, new_run, reason};

fn ids(runs: &[Run]) -> Vec<&str> {
    runs.iter().map(|run| run.run_id.as_str()).collect()
}

#[sqlx::test(migrations = false)]
async fn a_run_on_an_idle_thread_starts_at_once(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let run = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Reject))
        .await
        .unwrap();

    let thread = runtime.thread(&thread_id).await;

    assert_eq!(run.status(), RunStatus::Pending);
    assert_eq!(run.graph_id, GRAPH);
    assert_eq!(run.attempt, 0);
    assert_eq!(thread.status(), ThreadStatus::Busy);
    assert_eq!(thread.active_run_id, Some(run.run_id));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn creating_a_run_again_returns_it_without_a_second_run(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let request = new_run(&id(), MultitaskStrategy::Enqueue);

    let first = runtime
        .runs
        .clone()
        .create_run(request.clone())
        .await
        .unwrap();
    let again = runtime.runs.clone().create_run(request).await.unwrap();

    assert!(first.get_ref().created);
    assert!(!again.get_ref().created);
    assert_eq!(first.into_inner().run, again.into_inner().run);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_run_id_used_on_another_thread_is_refused(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let request = new_run(&id(), MultitaskStrategy::Enqueue);

    let mut on_another_thread = request.clone();
    on_another_thread.thread_id = id();

    runtime.create(request).await.unwrap();

    let refused = runtime.create(on_another_thread).await.unwrap_err();

    assert_eq!(
        reason(&refused),
        (Code::AlreadyExists, "RUN_ON_OTHER_THREAD".into())
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn reject_is_refused_while_the_thread_is_busy(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let active = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Reject))
        .await
        .unwrap();

    let refused = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Reject))
        .await
        .unwrap_err();

    assert_eq!(
        reason(&refused),
        (Code::FailedPrecondition, "THREAD_NOT_IDLE".into())
    );
    assert_eq!(detail(&refused, "thread_status").as_deref(), Some("busy"));
    assert_eq!(detail(&refused, "active_run_id"), Some(active.run_id));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn bad_requests_are_refused(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;

    let mut bad_id = new_run(&id(), MultitaskStrategy::Enqueue);
    bad_id.run_id = "run-1".into();

    let mut yields_and_steers = new_run(&id(), MultitaskStrategy::Steer);
    yields_and_steers.yields = true;

    let mut yields_and_answers = new_run(&id(), MultitaskStrategy::Enqueue);
    yields_and_answers.yields = true;
    yields_and_answers.interrupted_by = Some(id());

    let mut no_graph = new_run(&id(), MultitaskStrategy::Enqueue);
    no_graph.graph_id = String::new();

    for request in [bad_id, yields_and_steers, yields_and_answers, no_graph] {
        let refused = runtime.create(request).await.unwrap_err();

        assert_eq!(refused.code(), Code::InvalidArgument, "{refused:?}");
    }

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_run_keeps_the_callers_traceparent(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let traceparent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01";

    let mut request = Request::new(new_run(&id(), MultitaskStrategy::Enqueue));
    request
        .metadata_mut()
        .insert("traceparent", traceparent.parse().unwrap());

    let run = runtime
        .runs
        .clone()
        .create_run(request)
        .await
        .unwrap()
        .into_inner()
        .run
        .unwrap();

    assert_eq!(run.traceparent.as_deref(), Some(traceparent));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_run_is_read_with_or_without_its_input(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let run = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let with_input = runtime
        .runs
        .clone()
        .get_run(GetRunRequest {
            run_id: run.run_id.clone(),
            include_input: true,
        })
        .await
        .unwrap()
        .into_inner();

    let missing = runtime
        .runs
        .clone()
        .get_run(GetRunRequest {
            run_id: id(),
            include_input: false,
        })
        .await
        .unwrap_err();

    assert_eq!(with_input.input.as_deref(), Some(&b"{}"[..]));
    assert_eq!(runtime.run(&run.run_id).await, run);
    assert_eq!(reason(&missing), (Code::NotFound, "RUN_NOT_FOUND".into()));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn only_a_queued_run_takes_a_new_input(_: PgPoolOptions, options: PgConnectOptions) {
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

    let update = |run_id: String| UpdateRunRequest {
        run_id,
        input: b"{\"text\":\"edited\"}".to_vec(),
    };

    runtime
        .runs
        .clone()
        .update_run(update(queued.run_id.clone()))
        .await
        .unwrap();

    let refused = runtime
        .runs
        .clone()
        .update_run(update(active.run_id))
        .await
        .unwrap_err();

    let input = runtime
        .runs
        .clone()
        .get_run(GetRunRequest {
            run_id: queued.run_id,
            include_input: true,
        })
        .await
        .unwrap()
        .into_inner()
        .input;

    assert_eq!(input.as_deref(), Some(&b"{\"text\":\"edited\"}"[..]));
    assert_eq!(
        reason(&refused),
        (Code::FailedPrecondition, "RUN_NOT_QUEUED".into())
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn sending_a_queued_run_now_replaces_the_active_run(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let active = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();
    let first = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();
    let second = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let sent = runtime
        .runs
        .clone()
        .send_run_now(SendRunNowRequest {
            run_id: second.run_id.clone(),
        })
        .await
        .unwrap()
        .into_inner()
        .run
        .unwrap();

    let active = runtime.run(&active.run_id).await;

    assert_eq!(sent.status(), RunStatus::Pending);
    assert_eq!(sent.multitask_strategy(), MultitaskStrategy::Interrupt);
    assert_eq!(active.status(), RunStatus::Cancelled);
    assert_eq!(active.cancel_reason(), CancelReason::Superseded);
    assert_eq!(runtime.run(&first.run_id).await.status(), RunStatus::Queued);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn cancelling_ends_a_waiting_run_and_asks_a_running_one_to_stop(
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

    let cancel = |run_id: &str, queued_only| CancelRunRequest {
        run_id: run_id.to_owned(),
        queued_only,
    };

    let refused = runtime
        .runs
        .clone()
        .cancel_run(cancel(&running.run_id, true))
        .await
        .unwrap_err();

    let queued = runtime
        .runs
        .clone()
        .cancel_run(cancel(&queued.run_id, true))
        .await
        .unwrap()
        .into_inner()
        .run
        .unwrap();

    let running = runtime
        .runs
        .clone()
        .cancel_run(cancel(&running.run_id, false))
        .await
        .unwrap()
        .into_inner()
        .run
        .unwrap();

    assert_eq!(
        reason(&refused),
        (Code::FailedPrecondition, "RUN_NOT_QUEUED".into())
    );
    assert_eq!(queued.status(), RunStatus::Cancelled);
    assert_eq!(queued.cancel_reason(), CancelReason::Requested);
    assert!(queued.ended_at.is_some());
    assert_eq!(running.status(), RunStatus::Running);
    assert_eq!(running.cancel_reason(), CancelReason::Requested);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn runs_are_listed_newest_first_a_page_at_a_time(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let (one, two) = (id(), id());

    let first = runtime
        .create(new_run(&one, MultitaskStrategy::Enqueue))
        .await
        .unwrap();
    let second = runtime
        .create(new_run(&one, MultitaskStrategy::Enqueue))
        .await
        .unwrap();
    let other = runtime
        .create(new_run(&two, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let list = |request: ListRunsRequest| {
        let mut runs = runtime.runs.clone();

        async move { runs.list_runs(request).await.unwrap().into_inner() }
    };

    let page = list(ListRunsRequest {
        thread_ids: vec![one.clone()],
        page_size: 1,
        ..ListRunsRequest::default()
    })
    .await;

    let next = list(ListRunsRequest {
        thread_ids: vec![one.clone()],
        page_size: 1,
        page_token: page.next_page_token.clone(),
        ..ListRunsRequest::default()
    })
    .await;

    let queued = list(ListRunsRequest {
        statuses: vec![RunStatus::Queued.into()],
        ..ListRunsRequest::default()
    })
    .await;

    let by_id = list(ListRunsRequest {
        run_ids: vec![first.run_id.clone(), other.run_id.clone()],
        ..ListRunsRequest::default()
    })
    .await;

    let latest = list(ListRunsRequest {
        latest_per_thread: true,
        ..ListRunsRequest::default()
    })
    .await;

    assert_eq!(ids(&page.runs), [second.run_id.as_str()]);
    assert_eq!(ids(&next.runs), [first.run_id.as_str()]);
    assert_eq!(next.next_page_token, "");
    assert_eq!(ids(&queued.runs), [second.run_id.as_str()]);
    assert_eq!(
        ids(&by_id.runs),
        [other.run_id.as_str(), first.run_id.as_str()]
    );
    assert_eq!(
        ids(&latest.runs),
        [other.run_id.as_str(), second.run_id.as_str()]
    );

    runtime.stop().await;
}
