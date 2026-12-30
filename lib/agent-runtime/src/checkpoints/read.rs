use serde_json::Value;
use sqlx::PgPool;

use crate::{
    domain::ThreadId,
    proto::{Blob, CheckpointTuple, PendingWrite, TypedValue},
};

#[derive(Debug, Clone)]
pub(crate) struct CheckpointRow {
    thread_id: ThreadId,
    checkpoint_ns: String,
    checkpoint_id: String,
    parent_checkpoint_id: Option<String>,
    kind: String,
    checkpoint: Vec<u8>,
    channel_versions: Value,
    metadata: Value,
}

#[derive(Debug, Default)]
pub(crate) struct ListFilter {
    pub thread_id: Option<ThreadId>,
    pub checkpoint_ns: Option<String>,
    pub metadata: Option<Value>,
    pub before_checkpoint_id: Option<String>,
    pub limit: Option<i64>,
}

pub(crate) async fn load(
    pool: &PgPool,
    row: CheckpointRow,
) -> Result<CheckpointTuple, sqlx::Error> {
    let blobs = sqlx::query!(
        r#"
            SELECT b.channel, b.version, b.type AS kind, b.blob
            FROM jsonb_each_text($3) AS v (channel, version)
            JOIN checkpoint_blobs b
                ON b.thread_id = $1 AND b.checkpoint_ns = $2
                AND b.channel = v.channel AND b.version = v.version
            ORDER BY b.channel
        "#,
        row.thread_id as ThreadId,
        row.checkpoint_ns,
        &row.channel_versions
    )
    .fetch_all(pool)
    .await?
    .into_iter()
    .map(|blob| Blob {
        channel: blob.channel,
        version: blob.version,
        r#type: blob.kind,
        value: blob.blob,
    })
    .collect();

    let pending_writes = sqlx::query!(
        r#"
            SELECT task_id, channel, type AS kind, blob
            FROM checkpoint_writes
            WHERE thread_id = $1 AND checkpoint_ns = $2 AND checkpoint_id = $3
            ORDER BY task_path, task_id, idx
        "#,
        row.thread_id as ThreadId,
        row.checkpoint_ns,
        row.checkpoint_id
    )
    .fetch_all(pool)
    .await?
    .into_iter()
    .map(|write| PendingWrite {
        task_id: write.task_id,
        channel: write.channel,
        r#type: write.kind,
        value: write.blob,
    })
    .collect();

    Ok(CheckpointTuple {
        thread_id: row.thread_id.to_string(),
        checkpoint_ns: row.checkpoint_ns,
        checkpoint_id: row.checkpoint_id,
        parent_checkpoint_id: row.parent_checkpoint_id,
        checkpoint: Some(TypedValue {
            r#type: row.kind,
            value: row.checkpoint,
        }),
        channel_versions: row.channel_versions.to_string().into_bytes(),
        metadata: row.metadata.to_string().into_bytes(),
        blobs,
        pending_writes,
    })
}

pub(crate) async fn get_tuple(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint_ns: &str,
    checkpoint_id: Option<&str>,
) -> Result<Option<CheckpointTuple>, sqlx::Error> {
    let row = sqlx::query_as!(
        CheckpointRow,
        r#"
            SELECT thread_id AS "thread_id: ThreadId", checkpoint_ns, checkpoint_id,
                parent_checkpoint_id, type AS kind, checkpoint, channel_versions, metadata
            FROM checkpoints
            WHERE thread_id = $1 AND checkpoint_ns = $2
                AND ($3::text IS NULL OR checkpoint_id = $3)
            ORDER BY seq DESC
            LIMIT 1
        "#,
        thread_id as ThreadId,
        checkpoint_ns,
        checkpoint_id
    )
    .fetch_optional(pool)
    .await?;

    match row {
        Some(row) => Ok(Some(load(pool, row).await?)),
        None => Ok(None),
    }
}

pub(crate) async fn list(
    pool: &PgPool,
    filter: &ListFilter,
) -> Result<Vec<CheckpointRow>, sqlx::Error> {
    sqlx::query_as!(
        CheckpointRow,
        r#"
            SELECT thread_id AS "thread_id: ThreadId", checkpoint_ns, checkpoint_id,
                parent_checkpoint_id, type AS kind, checkpoint, channel_versions, metadata
            FROM checkpoints c
            WHERE ($1::uuid IS NULL OR c.thread_id = $1)
                AND ($2::text IS NULL OR c.checkpoint_ns = $2)
                AND ($3::jsonb IS NULL OR c.metadata @> $3)
                AND ($4::text IS NULL OR c.seq < (
                    SELECT min(b.seq) FROM checkpoints b
                    WHERE b.checkpoint_id = $4
                        AND ($1::uuid IS NULL OR b.thread_id = $1)
                        AND ($2::text IS NULL OR b.checkpoint_ns = $2)
                ))
            ORDER BY c.seq DESC
            LIMIT $5
        "#,
        filter.thread_id as Option<ThreadId>,
        filter.checkpoint_ns,
        filter.metadata,
        filter.before_checkpoint_id,
        filter.limit
    )
    .fetch_all(pool)
    .await
}
