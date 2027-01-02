use std::collections::HashMap;

use serde_json::Value;
use sqlx::{PgConnection, PgPool};

use crate::{
    domain::{RunId, ThreadId},
    proto::checkpoint::v1::{Blob, CheckpointTuple, PendingWrite, TypedValue},
};

pub(crate) const PAGE_SIZE: i64 = 1024;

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

#[derive(Debug, Clone)]
pub(crate) struct NewCheckpoint<'a> {
    pub checkpoint_ns: &'a str,
    pub checkpoint_id: &'a str,
    pub parent_checkpoint_id: Option<&'a str>,
    pub checkpoint: &'a TypedValue,
    pub channel_versions: Value,
    pub metadata: Value,
    pub blobs: &'a [Blob],
}

#[derive(Debug, Clone)]
pub(crate) struct WalkRow {
    pub checkpoint_id: String,
    pub parent_checkpoint_id: Option<String>,
    pub seq: i64,
    pub channel: String,
    pub version: Option<String>,
    pub seeded: bool,
}

pub(crate) async fn find_latest_writer(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Option<RunId>, sqlx::Error> {
    let writer = sqlx::query_scalar!(
        r#"
            SELECT run_id AS "run_id: RunId"
            FROM checkpoints
            WHERE thread_id = $1 AND checkpoint_ns = ''
            ORDER BY seq DESC
            LIMIT 1
        "#,
        thread_id as ThreadId
    )
    .fetch_optional(connection)
    .await?;

    Ok(writer.flatten())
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

pub(crate) async fn put_checkpoint(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    run_id: Option<RunId>,
    checkpoint: &NewCheckpoint<'_>,
) -> Result<(), sqlx::Error> {
    let channels: Vec<&str> = checkpoint
        .blobs
        .iter()
        .map(|blob| blob.channel.as_str())
        .collect();
    let versions: Vec<&str> = checkpoint
        .blobs
        .iter()
        .map(|blob| blob.version.as_str())
        .collect();
    let types: Vec<&str> = checkpoint
        .blobs
        .iter()
        .map(|blob| blob.r#type.as_str())
        .collect();
    let blobs: Vec<Option<&[u8]>> = checkpoint
        .blobs
        .iter()
        .map(|blob| blob.value.as_deref())
        .collect();

    sqlx::query!(
        r#"
            INSERT INTO checkpoint_blobs (thread_id, checkpoint_ns, channel, version, type, blob)
            SELECT $1, $2, b.channel, b.version, b.type, b.blob
            FROM unnest($3::text[], $4::text[], $5::text[], $6::bytea[])
                AS b (channel, version, type, blob)
            ON CONFLICT (thread_id, checkpoint_ns, channel, version) DO NOTHING
        "#,
        thread_id as ThreadId,
        checkpoint.checkpoint_ns,
        &channels as &[&str],
        &versions as &[&str],
        &types as &[&str],
        &blobs as &[Option<&[u8]>]
    )
    .execute(&mut *connection)
    .await?;

    sqlx::query!(
        r#"
            INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                run_id, type, checkpoint, channel_versions, metadata)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            ON CONFLICT (thread_id, checkpoint_ns, checkpoint_id) DO UPDATE
            SET run_id = EXCLUDED.run_id,
                type = EXCLUDED.type,
                checkpoint = EXCLUDED.checkpoint,
                channel_versions = EXCLUDED.channel_versions,
                metadata = EXCLUDED.metadata
        "#,
        thread_id as ThreadId,
        checkpoint.checkpoint_ns,
        checkpoint.checkpoint_id,
        checkpoint.parent_checkpoint_id,
        run_id as Option<RunId>,
        checkpoint.checkpoint.r#type,
        checkpoint.checkpoint.value,
        checkpoint.channel_versions,
        checkpoint.metadata
    )
    .execute(connection)
    .await?;

    Ok(())
}

pub(crate) async fn delete_thread_checkpoints(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "DELETE FROM checkpoint_writes WHERE thread_id = $1",
        thread_id as ThreadId
    )
    .execute(&mut *connection)
    .await?;

    sqlx::query!(
        "DELETE FROM checkpoint_blobs WHERE thread_id = $1",
        thread_id as ThreadId
    )
    .execute(&mut *connection)
    .await?;

    sqlx::query!(
        "DELETE FROM checkpoints WHERE thread_id = $1",
        thread_id as ThreadId
    )
    .execute(connection)
    .await?;

    Ok(())
}

pub(crate) async fn target(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint_ns: &str,
    checkpoint_id: Option<&str>,
) -> Result<Option<(String, i64)>, sqlx::Error> {
    let target = sqlx::query!(
        r#"
            SELECT checkpoint_id, seq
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

    Ok(target.map(|target| (target.checkpoint_id, target.seq)))
}

pub(crate) async fn walk_page(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint_ns: &str,
    cursor: i64,
    channels: &[String],
) -> Result<Vec<WalkRow>, sqlx::Error> {
    sqlx::query_as!(
        WalkRow,
        r#"
            SELECT c.checkpoint_id, c.parent_checkpoint_id, c.seq,
                ch.channel AS "channel!", c.channel_versions ->> ch.channel AS version,
                EXISTS (
                    SELECT 1 FROM checkpoint_blobs b
                    WHERE b.thread_id = $1 AND b.checkpoint_ns = $2
                        AND b.channel = ch.channel
                        AND b.version = c.channel_versions ->> ch.channel
                        AND b.type <> 'empty'
                ) AS "seeded!"
            FROM (
                SELECT checkpoint_id, parent_checkpoint_id, seq, channel_versions
                FROM checkpoints
                WHERE thread_id = $1 AND checkpoint_ns = $2 AND seq <= $3
                ORDER BY seq DESC
                LIMIT $4
            ) AS c
            CROSS JOIN unnest($5::text[]) AS ch (channel)
            ORDER BY c.seq DESC
        "#,
        thread_id as ThreadId,
        checkpoint_ns,
        cursor,
        PAGE_SIZE,
        channels
    )
    .fetch_all(pool)
    .await
}

pub(crate) async fn load_writes(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint_ns: &str,
    chains: &[(&str, &str)],
) -> Result<HashMap<(String, String), Vec<PendingWrite>>, sqlx::Error> {
    let (write_channels, write_checkpoints): (Vec<&str>, Vec<&str>) =
        chains.iter().copied().unzip();

    let mut writes = sqlx::query!(
        r#"
            SELECT w.checkpoint_id, w.channel, w.type AS kind, w.blob, w.task_id, w.task_path,
                w.idx
            FROM checkpoint_writes w
            JOIN unnest($3::text[], $4::text[]) AS p (channel, checkpoint_id)
                ON w.channel = p.channel AND w.checkpoint_id = p.checkpoint_id
            WHERE w.thread_id = $1 AND w.checkpoint_ns = $2
        "#,
        thread_id as ThreadId,
        checkpoint_ns,
        &write_channels as &[&str],
        &write_checkpoints as &[&str]
    )
    .fetch_all(pool)
    .await?;

    writes
        .sort_by(|a, b| (&a.task_path, &a.task_id, a.idx).cmp(&(&b.task_path, &b.task_id, b.idx)));

    let mut writes_at: HashMap<(String, String), Vec<PendingWrite>> = HashMap::new();

    for write in writes {
        writes_at
            .entry((write.channel.clone(), write.checkpoint_id))
            .or_default()
            .push(PendingWrite {
                task_id: write.task_id,
                channel: write.channel,
                r#type: write.kind,
                value: write.blob,
            });
    }

    Ok(writes_at)
}

pub(crate) async fn load_seeds(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint_ns: &str,
    seeds: &[(&str, &str)],
) -> Result<HashMap<(String, String), TypedValue>, sqlx::Error> {
    let (seed_channels, seed_versions): (Vec<&str>, Vec<&str>) = seeds.iter().copied().unzip();

    Ok(sqlx::query!(
        r#"
            SELECT b.channel, b.version, b.type AS kind, b.blob
            FROM checkpoint_blobs b
            JOIN unnest($3::text[], $4::text[]) AS p (channel, version)
                ON b.channel = p.channel AND b.version = p.version
            WHERE b.thread_id = $1 AND b.checkpoint_ns = $2 AND b.type <> 'empty'
        "#,
        thread_id as ThreadId,
        checkpoint_ns,
        &seed_channels as &[&str],
        &seed_versions as &[&str]
    )
    .fetch_all(pool)
    .await?
    .into_iter()
    .map(|seed| {
        (
            (seed.channel, seed.version),
            TypedValue {
                r#type: seed.kind,
                value: seed.blob.unwrap_or_default(),
            },
        )
    })
    .collect())
}
