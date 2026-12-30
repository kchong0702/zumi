use serde_json::{Map, Value};
use sqlx::{PgConnection, PgPool, Postgres, Transaction};

use crate::{
    domain::{RunId, ThreadId, ThreadStatus},
    proto::{PutCheckpoint, PutWrites},
    runs::ensure_thread,
};

use super::error::CheckpointsError;

fn json_object(bytes: &[u8], invalid: &'static str) -> Result<Value, CheckpointsError> {
    serde_json::from_slice::<Map<String, Value>>(bytes)
        .map(Value::Object)
        .map_err(|_| CheckpointsError::InvalidArgument(invalid))
}

async fn share_unleased(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Option<ThreadStatus>, CheckpointsError> {
    let thread = sqlx::query!(
        r#"
            SELECT t.status AS "status: ThreadStatus",
                (
                    SELECT r.id FROM runs r
                    WHERE r.thread_id = t.id AND r.status IN ('pending', 'running')
                ) AS "active_run_id: RunId"
            FROM threads t
            WHERE t.id = $1
            FOR SHARE OF t
        "#,
        thread_id as ThreadId
    )
    .fetch_optional(connection)
    .await?;

    match thread {
        Some(thread) if thread.status == ThreadStatus::Busy => {
            Err(CheckpointsError::ThreadNotIdle {
                status: thread.status,
                active_run_id: thread.active_run_id,
            })
        }
        thread => Ok(thread.map(|thread| thread.status)),
    }
}

pub(crate) async fn put_checkpoint(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    run_id: Option<RunId>,
    checkpoint: &PutCheckpoint,
) -> Result<(), CheckpointsError> {
    if checkpoint.checkpoint_id.is_empty() {
        return Err(CheckpointsError::InvalidArgument(
            "checkpoint_id must not be empty",
        ));
    }

    let value = checkpoint
        .checkpoint
        .as_ref()
        .ok_or(CheckpointsError::InvalidArgument("checkpoint is missing"))?;
    let channel_versions = json_object(
        &checkpoint.channel_versions,
        "channel_versions must be a JSON object",
    )?;
    let metadata = json_object(&checkpoint.metadata, "metadata must be a JSON object")?;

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
        value.r#type,
        value.value,
        channel_versions,
        metadata
    )
    .execute(connection)
    .await?;

    Ok(())
}

pub(crate) async fn put_writes(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    writes: &PutWrites,
) -> Result<(), CheckpointsError> {
    if writes.checkpoint_id.is_empty() || writes.task_id.is_empty() {
        return Err(CheckpointsError::InvalidArgument(
            "checkpoint_id and task_id must not be empty",
        ));
    }

    let indexes: Vec<i32> = writes.writes.iter().map(|write| write.idx).collect();
    let channels: Vec<&str> = writes
        .writes
        .iter()
        .map(|write| write.channel.as_str())
        .collect();
    let types: Vec<&str> = writes
        .writes
        .iter()
        .map(|write| write.r#type.as_str())
        .collect();
    let blobs: Vec<&[u8]> = writes
        .writes
        .iter()
        .map(|write| write.value.as_slice())
        .collect();

    sqlx::query!(
        r#"
            INSERT INTO checkpoint_writes (thread_id, checkpoint_ns, checkpoint_id, task_id,
                task_path, idx, channel, type, blob)
            SELECT $1, $2, $3, $4, $5, w.idx, w.channel, w.type, w.blob
            FROM unnest($6::int4[], $7::text[], $8::text[], $9::bytea[])
                AS w (idx, channel, type, blob)
            ON CONFLICT (thread_id, checkpoint_ns, checkpoint_id, task_id, idx) DO UPDATE
            SET channel = EXCLUDED.channel, type = EXCLUDED.type, blob = EXCLUDED.blob
            WHERE $10
        "#,
        thread_id as ThreadId,
        writes.checkpoint_ns,
        writes.checkpoint_id,
        writes.task_id,
        writes.task_path,
        &indexes,
        &channels as &[&str],
        &types as &[&str],
        &blobs as &[&[u8]],
        writes.replace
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

async fn begin_unleased(
    pool: &PgPool,
    thread_id: ThreadId,
) -> Result<Transaction<'static, Postgres>, CheckpointsError> {
    let mut transaction = pool.begin().await?;

    ensure_thread(&mut transaction, thread_id).await?;

    if share_unleased(&mut transaction, thread_id).await? == Some(ThreadStatus::Deleted) {
        return Err(CheckpointsError::ThreadNotFound);
    }

    Ok(transaction)
}

pub(crate) async fn put_unleased(
    pool: &PgPool,
    thread_id: ThreadId,
    checkpoint: &PutCheckpoint,
) -> Result<(), CheckpointsError> {
    let mut transaction = begin_unleased(pool, thread_id).await?;

    put_checkpoint(&mut transaction, thread_id, None, checkpoint).await?;

    transaction.commit().await?;

    Ok(())
}

pub(crate) async fn put_writes_unleased(
    pool: &PgPool,
    thread_id: ThreadId,
    writes: &PutWrites,
) -> Result<(), CheckpointsError> {
    let mut transaction = begin_unleased(pool, thread_id).await?;

    put_writes(&mut transaction, thread_id, writes).await?;

    transaction.commit().await?;

    Ok(())
}

pub(crate) async fn delete_unleased(
    pool: &PgPool,
    thread_id: ThreadId,
) -> Result<(), CheckpointsError> {
    let mut transaction = pool.begin().await?;

    share_unleased(&mut transaction, thread_id).await?;
    delete_thread_checkpoints(&mut transaction, thread_id).await?;

    transaction.commit().await?;

    Ok(())
}
