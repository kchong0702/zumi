use std::time::Duration;

use agent_runtime::proto::{
    checkpoint::v1::{
        Blob, CheckpointTuple, GetCheckpointTupleRequest, PutCheckpoint, PutWrites, TypedValue,
        Write,
    },
    run::v1::{MultitaskStrategy, RunStatus, stream_run_response},
    worker::v1::{dispatch_request, dispatch_response},
};
use serde_json::json;
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tonic::Code;

use crate::common::{Lessee, Runtime, id, new_run};

fn checkpoint(checkpoint_id: &str, value: Vec<u8>) -> PutCheckpoint {
    PutCheckpoint {
        checkpoint_ns: String::new(),
        checkpoint_id: checkpoint_id.into(),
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
            value: Some(value),
        }],
    }
}

async fn tuple(runtime: &Runtime, thread_id: &str) -> Option<CheckpointTuple> {
    runtime
        .checkpoints
        .clone()
        .get_checkpoint_tuple(GetCheckpointTupleRequest {
            thread_id: thread_id.into(),
            checkpoint_ns: String::new(),
            checkpoint_id: None,
        })
        .await
        .unwrap()
        .into_inner()
        .tuple
}

async fn stored_events(runtime: &Runtime, run_id: &str) -> i64 {
    sqlx::query_scalar("SELECT count(*) FROM run_events WHERE run_id = $1::uuid")
        .bind(run_id)
        .fetch_one(&runtime.pool)
        .await
        .unwrap()
}

async fn checkpoint_saved(worker: &mut Lessee) {
    let saved = worker.message().await;

    assert!(
        matches!(saved, dispatch_response::Message::CheckpointSaved(_)),
        "expected CheckpointSaved, got {saved:?}"
    );
}

#[sqlx::test(migrations = false)]
async fn events_are_stored_in_order_under_their_attempt(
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

    let payloads: Vec<String> = (0..100).map(|n| n.to_string()).collect();

    for chunk in payloads.chunks(10) {
        let chunk: Vec<&str> = chunk.iter().map(String::as_str).collect();
        worker.send_events(&chunk).await;
    }

    worker.finish(RunStatus::Success).await;

    let events: Vec<_> = runtime
        .stream_to_end(&created.run_id, 0)
        .await
        .into_iter()
        .filter_map(|frame| match frame {
            stream_run_response::Frame::Event(event) => Some(event),
            _ => None,
        })
        .collect();

    let stored: Vec<String> = events
        .iter()
        .map(|event| String::from_utf8(event.payload.clone()).unwrap())
        .collect();

    assert_eq!(stored, payloads);
    assert!(events.iter().all(|event| event.attempt == 1));
    assert!(events.windows(2).all(|pair| pair[0].id < pair[1].id));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_lingering_batch_is_stored_while_the_run_goes_on(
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
    worker.send_events(&["hello"]).await;

    for _ in 0..250 {
        if stored_events(&runtime, &created.run_id).await == 1 {
            break;
        }

        tokio::time::sleep(Duration::from_millis(20)).await;
    }

    assert_eq!(stored_events(&runtime, &created.run_id).await, 1);
    assert_eq!(
        runtime.run(&created.run_id).await.status(),
        RunStatus::Running
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_checkpoint_is_saved_with_the_events_sent_before_it(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start_with(options, |config| {
        config.streams.batch_linger = Duration::from_mins(1);
        config.streams.batch_size = 1000;
    })
    .await;
    let thread_id = id();
    let created = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;
    worker.send_events(&["one", "two", "three"]).await;

    assert!(worker.quiet(Duration::from_millis(200)).await);
    assert_eq!(stored_events(&runtime, &created.run_id).await, 0);

    worker
        .send(dispatch_request::Message::PutCheckpoint(checkpoint(
            "c1",
            b"state".to_vec(),
        )))
        .await;
    checkpoint_saved(&mut worker).await;

    assert_eq!(stored_events(&runtime, &created.run_id).await, 3);

    let tuple = tuple(&runtime, &thread_id).await.unwrap();

    assert_eq!(tuple.checkpoint_id, "c1");
    assert_eq!(tuple.blobs[0].value.as_deref(), Some(&b"state"[..]));

    let writer: Option<String> = sqlx::query_scalar(
        "SELECT run_id::text FROM checkpoints WHERE thread_id = $1::uuid AND checkpoint_id = 'c1'",
    )
    .bind(&thread_id)
    .fetch_one(&runtime.pool)
    .await
    .unwrap();

    assert_eq!(writer, Some(created.run_id));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn pending_writes_sent_on_the_lease_are_saved(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();
    runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut worker = Lessee::acquire(&runtime).await;
    worker.acquired().await;
    worker
        .send(dispatch_request::Message::PutCheckpoint(checkpoint(
            "c1",
            b"state".to_vec(),
        )))
        .await;
    checkpoint_saved(&mut worker).await;
    worker
        .send(dispatch_request::Message::PutWrites(PutWrites {
            checkpoint_ns: String::new(),
            checkpoint_id: "c1".into(),
            task_id: "task".into(),
            task_path: String::new(),
            writes: vec![Write {
                idx: 0,
                channel: "messages".into(),
                r#type: "msgpack".into(),
                value: b"next".to_vec(),
            }],
            replace: false,
        }))
        .await;

    assert!(matches!(
        worker.message().await,
        dispatch_response::Message::WritesSaved(_)
    ));

    let tuple = tuple(&runtime, &thread_id).await.unwrap();

    assert_eq!(tuple.pending_writes.len(), 1);
    assert_eq!(tuple.pending_writes[0].value, b"next");

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_checkpoint_bigger_than_grpcs_default_limit_is_saved(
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
    worker.acquired().await;
    worker
        .send(dispatch_request::Message::PutCheckpoint(checkpoint(
            "big",
            vec![7; 5 << 20],
        )))
        .await;
    checkpoint_saved(&mut worker).await;

    let tuple = tuple(&runtime, &thread_id).await.unwrap();

    assert_eq!(tuple.blobs[0].value.as_ref().map(Vec::len), Some(5 << 20));

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_resumed_attempt_is_told_it_wrote_the_latest_checkpoint(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let created = runtime
        .create(new_run(&id(), MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let mut first = Lessee::acquire(&runtime).await;

    assert!(!first.acquired().await.resuming);

    first
        .send(dispatch_request::Message::PutCheckpoint(checkpoint(
            "c1",
            b"state".to_vec(),
        )))
        .await;
    checkpoint_saved(&mut first).await;
    drop(first);

    runtime
        .wait_for_status(&created.run_id, RunStatus::Pending)
        .await;

    let mut second = Lessee::acquire(&runtime).await;
    let acquired = second.acquired().await;

    assert!(acquired.resuming);
    assert_eq!(acquired.run.unwrap().attempt, 2);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_bad_checkpoint_is_refused_and_costs_the_run_an_attempt(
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
    worker
        .send(dispatch_request::Message::PutCheckpoint(checkpoint(
            "",
            b"state".to_vec(),
        )))
        .await;

    assert_eq!(
        worker.next().await.unwrap_err().code(),
        Code::InvalidArgument
    );

    let abandoned = runtime
        .wait_for_status(&created.run_id, RunStatus::Pending)
        .await;

    assert_eq!(abandoned.attempt, 1);

    runtime.stop().await;
}
