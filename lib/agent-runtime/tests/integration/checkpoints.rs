use agent_runtime::proto::{
    checkpoint::v1::{
        Blob, CheckpointTuple, DeleteThreadCheckpointsRequest, GetCheckpointTupleRequest,
        GetDeltaChannelHistoryRequest, ListCheckpointsRequest, PutCheckpoint, PutCheckpointRequest,
        PutWrites, PutWritesRequest, TypedValue, Write,
    },
    run::v1::MultitaskStrategy,
};
use serde_json::{Value, json};
use sqlx::postgres::{PgConnectOptions, PgPoolOptions};
use tokio_stream::StreamExt;
use tonic::Code;

use crate::common::{Runtime, detail, id, new_run, reason};

fn checkpoint(checkpoint_id: &str, parent: Option<&str>, versions: &Value) -> PutCheckpoint {
    PutCheckpoint {
        checkpoint_ns: String::new(),
        checkpoint_id: checkpoint_id.to_owned(),
        parent_checkpoint_id: parent.map(str::to_owned),
        checkpoint: Some(TypedValue {
            r#type: "json".into(),
            value: format!("{{\"id\":\"{checkpoint_id}\"}}").into_bytes(),
        }),
        channel_versions: versions.to_string().into_bytes(),
        metadata: json!({ "source": "loop", "step": checkpoint_id })
            .to_string()
            .into_bytes(),
        blobs: Vec::new(),
    }
}

fn blob(channel: &str, version: &str, value: &str) -> Blob {
    Blob {
        channel: channel.into(),
        version: version.into(),
        r#type: "json".into(),
        value: Some(value.as_bytes().to_vec()),
    }
}

fn writes(checkpoint_id: &str, task_id: &str, values: &[(&str, &str)]) -> PutWrites {
    PutWrites {
        checkpoint_ns: String::new(),
        checkpoint_id: checkpoint_id.to_owned(),
        task_id: task_id.to_owned(),
        task_path: "~loop".into(),
        writes: values
            .iter()
            .zip(0..)
            .map(|((channel, value), idx)| Write {
                idx,
                channel: (*channel).into(),
                r#type: "json".into(),
                value: value.as_bytes().to_vec(),
            })
            .collect(),
        replace: false,
    }
}

impl Runtime {
    async fn put(&self, thread_id: &str, checkpoint: PutCheckpoint) {
        self.checkpoints
            .clone()
            .put_checkpoint(PutCheckpointRequest {
                thread_id: thread_id.to_owned(),
                checkpoint: Some(checkpoint),
            })
            .await
            .unwrap();
    }

    async fn put_writes(&self, thread_id: &str, writes: PutWrites) {
        self.checkpoints
            .clone()
            .put_writes(PutWritesRequest {
                thread_id: thread_id.to_owned(),
                writes: Some(writes),
            })
            .await
            .unwrap();
    }

    async fn tuple(&self, thread_id: &str, checkpoint_id: Option<&str>) -> Option<CheckpointTuple> {
        self.checkpoints
            .clone()
            .get_checkpoint_tuple(GetCheckpointTupleRequest {
                thread_id: thread_id.to_owned(),
                checkpoint_ns: String::new(),
                checkpoint_id: checkpoint_id.map(str::to_owned),
            })
            .await
            .unwrap()
            .into_inner()
            .tuple
    }

    async fn listed(&self, request: ListCheckpointsRequest) -> Vec<String> {
        let mut stream = self
            .checkpoints
            .clone()
            .list_checkpoints(request)
            .await
            .unwrap()
            .into_inner();

        let mut ids = Vec::new();

        while let Some(response) = stream.next().await {
            ids.push(response.unwrap().tuple.unwrap().checkpoint_id);
        }

        ids
    }

    async fn history(
        &self,
        thread_id: &str,
        checkpoint_id: Option<&str>,
        channel: &str,
    ) -> (Option<String>, Vec<String>) {
        let mut channels = self
            .checkpoints
            .clone()
            .get_delta_channel_history(GetDeltaChannelHistoryRequest {
                thread_id: thread_id.to_owned(),
                checkpoint_ns: String::new(),
                checkpoint_id: checkpoint_id.map(str::to_owned),
                channels: vec![channel.to_owned()],
            })
            .await
            .unwrap()
            .into_inner()
            .channels;

        let history = channels.remove(channel).unwrap();
        let text = |bytes: Vec<u8>| String::from_utf8(bytes).unwrap();

        (
            history.seed.map(|seed| text(seed.value)),
            history
                .writes
                .into_iter()
                .map(|write| text(write.value))
                .collect(),
        )
    }
}

#[sqlx::test(migrations = false)]
async fn a_checkpoint_comes_back_with_its_values_and_pending_writes(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let mut first = checkpoint("1", None, &json!({ "messages": "1", "count": "1" }));
    first.blobs = vec![blob("messages", "1", "[\"hi\"]"), blob("count", "1", "1")];

    let mut second = checkpoint("2", Some("1"), &json!({ "messages": "2", "count": "1" }));
    second.blobs = vec![blob("messages", "2", "[\"hi\",\"there\"]")];

    runtime.put(&thread_id, first).await;
    runtime
        .put_writes(
            &thread_id,
            writes("1", "b", &[("messages", "\"x\""), ("count", "2")]),
        )
        .await;
    runtime
        .put_writes(&thread_id, writes("1", "a", &[("messages", "\"y\"")]))
        .await;
    runtime.put(&thread_id, second).await;

    let latest = runtime.tuple(&thread_id, None).await.unwrap();
    let first = runtime.tuple(&thread_id, Some("1")).await.unwrap();

    let values: Vec<_> = latest
        .blobs
        .iter()
        .map(|blob| (blob.channel.as_str(), blob.value.as_deref()))
        .collect();
    let pending: Vec<_> = first
        .pending_writes
        .iter()
        .map(|write| (write.task_id.as_str(), write.channel.as_str()))
        .collect();
    let metadata: Value = serde_json::from_slice(&latest.metadata).unwrap();

    assert_eq!(latest.checkpoint_id, "2");
    assert_eq!(latest.parent_checkpoint_id.as_deref(), Some("1"));
    assert_eq!(
        values,
        [
            ("count", Some(&b"1"[..])),
            ("messages", Some(&b"[\"hi\",\"there\"]"[..]))
        ]
    );
    assert_eq!(metadata, json!({ "source": "loop", "step": "2" }));
    assert_eq!(latest.pending_writes, []);
    assert_eq!(
        pending,
        [("a", "messages"), ("b", "messages"), ("b", "count")]
    );
    assert!(runtime.tuple(&thread_id, Some("9")).await.is_none());

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn checkpoints_are_listed_newest_first(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    for (checkpoint_id, parent) in [("1", None), ("2", Some("1")), ("3", Some("2"))] {
        runtime
            .put(&thread_id, checkpoint(checkpoint_id, parent, &json!({})))
            .await;
    }

    let on_thread = || ListCheckpointsRequest {
        thread_id: Some(thread_id.clone()),
        ..ListCheckpointsRequest::default()
    };

    let all = runtime.listed(on_thread()).await;
    let before = runtime
        .listed(ListCheckpointsRequest {
            before_checkpoint_id: Some("3".into()),
            ..on_thread()
        })
        .await;
    let limited = runtime
        .listed(ListCheckpointsRequest {
            limit: Some(1),
            ..on_thread()
        })
        .await;
    let filtered = runtime
        .listed(ListCheckpointsRequest {
            metadata_filter: Some(json!({ "step": "2" }).to_string().into_bytes()),
            ..on_thread()
        })
        .await;

    assert_eq!(all, ["3", "2", "1"]);
    assert_eq!(before, ["2", "1"]);
    assert_eq!(limited, ["3"]);
    assert_eq!(filtered, ["2"]);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_checkpoint_outside_a_lease_waits_for_an_idle_thread(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let run = runtime
        .create(new_run(&thread_id, MultitaskStrategy::Enqueue))
        .await
        .unwrap();

    let refused = runtime
        .checkpoints
        .clone()
        .put_checkpoint(PutCheckpointRequest {
            thread_id: thread_id.clone(),
            checkpoint: Some(checkpoint("1", None, &json!({}))),
        })
        .await
        .unwrap_err();

    let mut not_json = checkpoint("1", None, &json!({}));
    not_json.metadata = b"step".to_vec();

    let bad = runtime
        .checkpoints
        .clone()
        .put_checkpoint(PutCheckpointRequest {
            thread_id: id(),
            checkpoint: Some(not_json),
        })
        .await
        .unwrap_err();

    assert_eq!(
        reason(&refused),
        (Code::FailedPrecondition, "THREAD_NOT_IDLE".into())
    );
    assert_eq!(detail(&refused, "active_run_id"), Some(run.run_id));
    assert_eq!(bad.code(), Code::InvalidArgument);

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_threads_checkpoints_are_deleted(_: PgPoolOptions, options: PgConnectOptions) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    runtime
        .put(&thread_id, checkpoint("1", None, &json!({})))
        .await;
    runtime
        .put_writes(&thread_id, writes("1", "a", &[("messages", "1")]))
        .await;

    runtime
        .checkpoints
        .clone()
        .delete_thread_checkpoints(DeleteThreadCheckpointsRequest {
            thread_id: thread_id.clone(),
        })
        .await
        .unwrap();

    assert!(runtime.tuple(&thread_id, None).await.is_none());

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_delta_channel_is_rebuilt_from_its_last_stored_value_and_later_writes(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    let mut first = checkpoint("1", None, &json!({ "messages": "1" }));
    first.blobs = vec![blob("messages", "1", "[\"a\"]")];

    runtime.put(&thread_id, first).await;
    runtime
        .put_writes(&thread_id, writes("1", "t", &[("messages", "\"b\"")]))
        .await;
    runtime
        .put(
            &thread_id,
            checkpoint("2", Some("1"), &json!({ "messages": "2" })),
        )
        .await;
    runtime
        .put_writes(&thread_id, writes("2", "t", &[("messages", "\"c\"")]))
        .await;
    runtime
        .put(
            &thread_id,
            checkpoint("3", Some("2"), &json!({ "messages": "3" })),
        )
        .await;
    runtime
        .put_writes(&thread_id, writes("3", "t", &[("messages", "\"d\"")]))
        .await;

    let seed = Some("[\"a\"]".to_owned());

    assert_eq!(
        runtime.history(&thread_id, None, "messages").await,
        (seed.clone(), vec!["\"b\"".to_owned(), "\"c\"".to_owned()])
    );
    assert_eq!(
        runtime.history(&thread_id, Some("2"), "messages").await,
        (seed, vec!["\"b\"".to_owned()])
    );
    assert_eq!(
        runtime.history(&thread_id, None, "files").await,
        (None, Vec::new())
    );
    assert_eq!(
        runtime.history(&thread_id, Some("9"), "messages").await,
        (None, Vec::new())
    );

    runtime.stop().await;
}

#[sqlx::test(migrations = false)]
async fn a_delta_history_longer_than_a_page_is_read_whole(
    _: PgPoolOptions,
    options: PgConnectOptions,
) {
    let runtime = Runtime::start(options).await;
    let thread_id = id();

    sqlx::query("INSERT INTO threads (id) VALUES ($1::uuid)")
        .bind(&thread_id)
        .execute(&runtime.pool)
        .await
        .unwrap();

    sqlx::query(
        "INSERT INTO checkpoints (thread_id, checkpoint_id, parent_checkpoint_id, type, \
         checkpoint, channel_versions, metadata) \
         SELECT $1::uuid, lpad(n::text, 6, '0'), \
         CASE WHEN n > 1 THEN lpad((n - 1)::text, 6, '0') END, 'json', '\\x7b7d', \
         jsonb_build_object('messages', n::text), '{}' \
         FROM generate_series(1, 1100) AS n ORDER BY n",
    )
    .bind(&thread_id)
    .execute(&runtime.pool)
    .await
    .unwrap();

    sqlx::query(
        "INSERT INTO checkpoint_blobs (thread_id, channel, version, type, blob) \
         VALUES ($1::uuid, 'messages', '1', 'json', '\\x5b5d')",
    )
    .bind(&thread_id)
    .execute(&runtime.pool)
    .await
    .unwrap();

    sqlx::query(
        "INSERT INTO checkpoint_writes (thread_id, checkpoint_id, task_id, idx, channel, type, \
         blob) \
         SELECT $1::uuid, lpad(n::text, 6, '0'), 't', 0, 'messages', 'json', \
         convert_to(n::text, 'UTF8') \
         FROM generate_series(1, 1100) AS n",
    )
    .bind(&thread_id)
    .execute(&runtime.pool)
    .await
    .unwrap();

    let (seed, writes) = runtime.history(&thread_id, None, "messages").await;

    assert_eq!(seed.as_deref(), Some("[]"));
    assert_eq!(writes.len(), 1099);
    assert_eq!(writes.first().map(String::as_str), Some("1"));
    assert_eq!(writes.last().map(String::as_str), Some("1099"));

    runtime.stop().await;
}
