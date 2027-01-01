use std::{future::Future, time::Duration};

use agent_runtime::{
    config::Config,
    proto::{
        checkpoint::v1::{Blob, GetCheckpointTupleRequest, PutCheckpoint, TypedValue},
        run::v1::{CancelReason, CancelRunRequest, CreateRunRequest, MultitaskStrategy, RunStatus},
        thread::v1::{DeleteThreadRequest, ThreadStatus},
        worker::v1::{dispatch_request, dispatch_response},
    },
};
use serde_json::json;
use sqlx::{
    Connection,
    postgres::{PgConnectOptions, PgPoolOptions},
};
use tokio::time::sleep;
use tonic::Code;

use crate::common::{Lessee, Runtime, database, id, new_run, reason, wait_for_lock_waits};

fn checkpoint() -> PutCheckpoint {
    PutCheckpoint {
        checkpoint_ns: String::new(),
        checkpoint_id: "c1".into(),
        parent_checkpoint_id: None,
        checkpoint: Some(TypedValue {
            r#type: "msgpack".into(),
            value: b"{}".to_vec(),
        }),
        channel_versions: json!({ "messages": "1" }).to_string().into_bytes(),
        metadata: json!({ "step": 1 }).to_string().into_bytes(),
        blobs: vec![Blob {
            channel: "messages".into(),
            version: "1".into(),
            r#type: "msgpack".into(),
            value: Some(b"state".to_vec()),
        }],
    }
}

async fn has_checkpoint(runtime: &Runtime, thread_id: &str) -> bool {
    runtime
        .checkpoints
        .clone()
        .get_checkpoint_tuple(GetCheckpointTupleRequest {
            thread_id: thread_id.into(),
            checkpoint_ns: String::new(),
            checkpoint_id: None,
        })
        .await
        .is_ok_and(|tuple| tuple.into_inner().tuple.is_some())
}

async fn during_a_checkpoint<F>(
    options: PgConnectOptions,
    act: impl FnOnce(Runtime, String) -> F,
) -> (Runtime, Lessee, String, dispatch_response::Message)
where
    F: Future<Output = Runtime> + Send + 'static,
{
    let leasing = Runtime::start(options.clone()).await;
    let acting = Runtime::start(options.clone()).await;
    let thread_id = id();
    leasing
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&leasing).await;
    worker.acquired().await;

    let mut blocker = database(&options).await;
    let mut watcher = database(&options).await;
    let mut transaction = blocker.begin().await.unwrap();

    sqlx::query(
        "INSERT INTO checkpoint_blobs (thread_id, checkpoint_ns, channel, version, type, blob) \
         VALUES ($1::uuid, '', 'messages', '1', 'msgpack', 'held')",
    )
    .bind(&thread_id)
    .execute(&mut *transaction)
    .await
    .unwrap();

    worker
        .send(dispatch_request::Message::PutCheckpoint(checkpoint()))
        .await;
    wait_for_lock_waits(&mut watcher, 1).await;

    let action = tokio::spawn(act(acting, thread_id.clone()));

    wait_for_lock_waits(&mut watcher, 2).await;
    transaction.rollback().await.unwrap();

    let saved = worker.message().await;
    let acting = action.await.unwrap();

    assert!(
        matches!(saved, dispatch_response::Message::CheckpointSaved(_)),
        "expected CheckpointSaved, got {saved:?}"
    );

    let after = worker.message().await;

    acting.stop().await;

    (leasing, worker, thread_id, after)
}

#[sqlx::test(migrations = false)]
async fn a_cancel_during_a_checkpoint_waits_for_it_then_reaches_the_worker(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let (leasing, mut worker, thread_id, after) =
        during_a_checkpoint(options, |acting, thread_id| async move {
            let run_id = acting.thread(&thread_id).await.active_run_id.unwrap();
            acting
                .runs
                .clone()
                .cancel_run(CancelRunRequest {
                    run_id,
                    queued_only: false,
                })
                .await
                .unwrap();
            acting
        })
        .await;

    let dispatch_response::Message::CancelRequested(cancel) = after else {
        panic!("expected CancelRequested, got {after:?}");
    };

    assert_eq!(cancel.reason(), CancelReason::Requested);
    assert!(has_checkpoint(&leasing, &thread_id).await);
    assert_eq!(
        worker.finish(RunStatus::Cancelled).await.status(),
        RunStatus::Cancelled
    );

    leasing.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_delete_during_a_checkpoint_removes_the_checkpoint_it_saved(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let (leasing, mut worker, thread_id, after) =
        during_a_checkpoint(options, |acting, thread_id| async move {
            acting
                .threads
                .clone()
                .delete_thread(DeleteThreadRequest { thread_id })
                .await
                .unwrap();
            acting
        })
        .await;

    assert!(
        matches!(after, dispatch_response::Message::RunLost(_)),
        "{after:?}"
    );
    assert_eq!(worker.next().await.unwrap(), None);
    assert!(!has_checkpoint(&leasing, &thread_id).await);

    let checkpoints: i64 =
        sqlx::query_scalar("SELECT count(*) FROM checkpoints WHERE thread_id = $1::uuid")
            .bind(&thread_id)
            .fetch_one(&leasing.pool)
            .await
            .unwrap();

    assert_eq!(checkpoints, 0);

    leasing.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_superseding_run_during_a_checkpoint_stops_the_run_after_it(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let (leasing, mut worker, thread_id, after) =
        during_a_checkpoint(options, |acting, thread_id| async move {
            acting
                .create(new_run(&thread_id, MultitaskStrategy::Interrupt))
                .await
                .unwrap();
            acting
        })
        .await;

    let dispatch_response::Message::CancelRequested(cancel) = after else {
        panic!("expected CancelRequested, got {after:?}");
    };

    assert_eq!(cancel.reason(), CancelReason::Superseded);
    assert!(has_checkpoint(&leasing, &thread_id).await);

    let superseded = worker.finish(RunStatus::Cancelled).await;

    assert_eq!(superseded.cancel_reason(), CancelReason::Superseded);

    let mut next = Lessee::acquire(&leasing).await;

    assert!(!next.acquired().await.resuming);

    leasing.stop().await;
}

#[sqlx::test(migrations = false)]
async fn the_sweep_spares_a_lease_renewed_while_it_waited(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let slow_heartbeat = |config: &mut Config| {
        config.leases.heartbeat = Duration::from_secs(1);
        config.leases.dead_after = Duration::from_secs(3);
        config.leases.sweep_interval = Duration::from_millis(50);
    };
    let leasing = Runtime::start_with(options.clone(), slow_heartbeat).await;
    let sweeping = Runtime::start_with(options.clone(), slow_heartbeat).await;
    let thread_id = id();
    let created = leasing
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&leasing).await;
    worker.acquired().await;

    let mut blocker = database(&options).await;
    let mut watcher = database(&options).await;
    let mut transaction = blocker.begin().await.unwrap();

    sqlx::query("SELECT 1 FROM threads WHERE id = $1::uuid FOR NO KEY UPDATE")
        .bind(&thread_id)
        .execute(&mut *transaction)
        .await
        .unwrap();
    sqlx::query("UPDATE runs SET heartbeat_at = now() - interval '1 hour' WHERE id = $1::uuid")
        .bind(&created.run_id)
        .execute(&mut watcher)
        .await
        .unwrap();

    wait_for_lock_waits(&mut watcher, 1).await;

    for _ in 0..250 {
        let renewed: bool = sqlx::query_scalar(
            "SELECT heartbeat_at > now() - interval '1 minute' FROM runs WHERE id = $1::uuid",
        )
        .bind(&created.run_id)
        .fetch_one(&mut watcher)
        .await
        .unwrap();

        if renewed {
            break;
        }

        sleep(Duration::from_millis(20)).await;
    }

    transaction.rollback().await.unwrap();

    assert!(worker.quiet(Duration::from_millis(500)).await);

    let run = leasing.run(&created.run_id).await;

    assert_eq!(run.status(), RunStatus::Running);
    assert_eq!(run.attempt, 1);
    assert_eq!(
        worker.finish(RunStatus::Success).await.status(),
        RunStatus::Success
    );

    sweeping.stop().await;
    leasing.stop().await;
}

#[sqlx::test(migrations = false)]
async fn only_one_of_two_answers_to_a_pause_is_taken(_: PgPoolOptions, options: PgConnectOptions) {
    let first = Runtime::start(options.clone()).await;
    let second = Runtime::start(options.clone()).await;
    let thread_id = id();
    let paused = first
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    first.pause(&thread_id, &paused.run_id).await;

    let mut blocker = database(&options).await;
    let mut watcher = database(&options).await;
    let mut transaction = blocker.begin().await.unwrap();

    sqlx::query("SELECT 1 FROM threads WHERE id = $1::uuid FOR NO KEY UPDATE")
        .bind(&thread_id)
        .execute(&mut *transaction)
        .await
        .unwrap();

    let answers = [&first, &second].map(|runtime| {
        let mut runs = runtime.runs.clone();
        let answer = CreateRunRequest {
            interrupted_by: Some(paused.run_id.clone()),
            ..new_run(&thread_id, MultitaskStrategy::Reject)
        };
        tokio::spawn(async move { runs.create_run(answer).await })
    });

    wait_for_lock_waits(&mut watcher, 2).await;
    transaction.rollback().await.unwrap();

    let mut taken = Vec::new();
    let mut refused = Vec::new();

    for answer in answers {
        match answer.await.unwrap() {
            Ok(run) => taken.push(run.into_inner()),
            Err(status) => refused.push(reason(&status)),
        }
    }

    assert_eq!(taken.len(), 1);
    assert_eq!(
        refused,
        [(Code::FailedPrecondition, "THREAD_CHANGED".to_owned())]
    );

    let thread = first.thread(&thread_id).await;

    assert_eq!(thread.status(), ThreadStatus::Busy);
    assert_eq!(thread.interrupted_by, None);

    second.stop().await;
    first.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_cancel_committed_right_after_the_lease_reaches_the_worker(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let notices_only = |config: &mut Config| {
        config.leases.heartbeat = Duration::from_secs(20);
        config.leases.dead_after = Duration::from_secs(60);
        config.streams.poll_interval = Duration::from_secs(60);
    };
    let leasing = Runtime::start_with(options.clone(), notices_only).await;
    let cancelling = Runtime::start_with(options.clone(), notices_only).await;
    let created = leasing
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut blocker = database(&options).await;
    let mut watcher = database(&options).await;
    let mut transaction = blocker.begin().await.unwrap();

    sqlx::query("LOCK TABLE checkpoints IN ACCESS EXCLUSIVE MODE")
        .execute(&mut *transaction)
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&leasing).await;

    wait_for_lock_waits(&mut watcher, 1).await;

    let mut runs = cancelling.runs.clone();
    let run_id = created.run_id.clone();
    let cancel = tokio::spawn(async move {
        runs.cancel_run(CancelRunRequest {
            run_id,
            queued_only: false,
        })
        .await
    });

    wait_for_lock_waits(&mut watcher, 2).await;
    transaction.rollback().await.unwrap();

    let run = worker.acquired().await.run.unwrap();

    cancel.await.unwrap().unwrap();

    let dispatch_response::Message::CancelRequested(told) = worker.message().await else {
        panic!("expected CancelRequested");
    };

    assert_eq!(run.run_id, created.run_id);
    assert_eq!(told.reason(), CancelReason::Requested);

    cancelling.stop().await;
    leasing.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_heartbeat_while_a_claim_commits_keeps_the_lease(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options.clone()).await;
    runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut blocker = database(&options).await;
    let mut watcher = database(&options).await;

    sqlx::query(
        "CREATE FUNCTION hold_claim() RETURNS trigger LANGUAGE plpgsql AS \
         $$ BEGIN PERFORM pg_advisory_xact_lock(1); RETURN NULL; END $$",
    )
    .execute(&mut watcher)
    .await
    .unwrap();
    sqlx::query(
        "CREATE CONSTRAINT TRIGGER hold_claim AFTER UPDATE ON runs \
         DEFERRABLE INITIALLY DEFERRED FOR EACH ROW \
         WHEN (OLD.status = 'pending' AND NEW.status = 'running') \
         EXECUTE FUNCTION hold_claim()",
    )
    .execute(&mut watcher)
    .await
    .unwrap();

    let mut transaction = blocker.begin().await.unwrap();

    sqlx::query("SELECT pg_advisory_xact_lock(1)")
        .execute(&mut *transaction)
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;

    wait_for_lock_waits(&mut watcher, 1).await;
    sleep(Duration::from_millis(400)).await;
    transaction.rollback().await.unwrap();

    worker.acquired().await;

    assert!(worker.quiet(Duration::from_millis(500)).await);
    assert_eq!(
        worker.finish(RunStatus::Success).await.status(),
        RunStatus::Success
    );

    runtime.stop().await;
}
