use sqlx::{PgConnection, PgPool};

use crate::{domain::ThreadId, proto::checkpoint::v1::PutWrites};

use super::{StorageError, checkpoints::begin_unleased};

pub(crate) async fn put_writes(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    writes: &PutWrites,
) -> Result<(), StorageError> {
    if writes.checkpoint_id.is_empty() || writes.task_id.is_empty() {
        return Err(StorageError::InvalidArgument(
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

pub(crate) async fn put_writes_unleased(
    pool: &PgPool,
    thread_id: ThreadId,
    writes: &PutWrites,
) -> Result<(), StorageError> {
    let mut transaction = begin_unleased(pool, thread_id).await?;

    put_writes(&mut transaction, thread_id, writes).await?;

    transaction.commit().await?;

    Ok(())
}
