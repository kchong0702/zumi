use sqlx::{PgConnection, PgPool};

use crate::{
    models::{CancelReason, RunId, RunStatus, Thread, ThreadId, ThreadStatus},
    signals::{self, Channel},
};

use super::{
    StorageError, checkpoints, events,
    runs::{Ending, end, lock_unended_runs, promote, request_stop},
};

#[derive(Debug, Clone, Copy)]
pub(crate) struct LockedThread {
    pub id: ThreadId,
    pub status: ThreadStatus,
    pub interrupted_by: Option<RunId>,
}

pub(crate) async fn ensure_thread(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "INSERT INTO threads (id) VALUES ($1) ON CONFLICT (id) DO NOTHING",
        thread_id as ThreadId
    )
    .execute(connection)
    .await?;

    Ok(())
}

pub(crate) async fn lock_thread(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Option<LockedThread>, sqlx::Error> {
    sqlx::query_as!(
        LockedThread,
        r#"
            SELECT id AS "id: ThreadId", status AS "status: ThreadStatus",
                interrupted_by AS "interrupted_by: RunId"
            FROM threads
            WHERE id = $1
            FOR NO KEY UPDATE
        "#,
        thread_id as ThreadId
    )
    .fetch_optional(connection)
    .await
}

pub(crate) async fn set_thread(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    status: ThreadStatus,
    interrupted_by: Option<RunId>,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "UPDATE threads SET status = $2, interrupted_by = $3 WHERE id = $1",
        thread_id as ThreadId,
        status as ThreadStatus,
        interrupted_by as Option<RunId>
    )
    .execute(connection)
    .await?;

    Ok(())
}

async fn find(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Option<Thread>, sqlx::Error> {
    sqlx::query_as!(
        Thread,
        r#"
            SELECT t.id AS "id: ThreadId", t.status AS "status: ThreadStatus",
                t.interrupted_by AS "interrupted_by: RunId",
                (
                    SELECT r.id FROM runs r
                    WHERE r.thread_id = t.id AND r.status IN ('pending', 'running')
                ) AS "active_run_id: RunId"
            FROM threads t
            WHERE t.id = $1 AND t.status <> 'deleted'
        "#,
        thread_id as ThreadId
    )
    .fetch_optional(connection)
    .await
}

pub(crate) async fn get(pool: &PgPool, thread_id: ThreadId) -> Result<Thread, StorageError> {
    let mut connection = pool.acquire().await?;

    find(&mut connection, thread_id)
        .await?
        .ok_or(StorageError::ThreadNotFound)
}

pub(crate) async fn cancel(pool: &PgPool, thread_id: ThreadId) -> Result<Thread, StorageError> {
    let mut transaction = pool.begin().await?;

    lock_thread(&mut transaction, thread_id)
        .await?
        .filter(|thread| thread.status != ThreadStatus::Deleted)
        .ok_or(StorageError::ThreadNotFound)?;

    let (queued, active): (Vec<_>, Vec<_>) = lock_unended_runs(&mut transaction, thread_id)
        .await?
        .into_iter()
        .partition(|run| run.status == RunStatus::Queued);

    for run in queued.iter().chain(&active) {
        if run.status == RunStatus::Running {
            request_stop(&mut transaction, run.id, CancelReason::Requested).await?;
        } else {
            end(
                &mut transaction,
                run,
                Ending::cancelled(CancelReason::Requested),
            )
            .await?;
        }
    }

    let thread = find(&mut transaction, thread_id)
        .await?
        .ok_or(StorageError::ThreadNotFound)?;

    transaction.commit().await?;

    Ok(thread)
}

pub(crate) async fn release(
    pool: &PgPool,
    thread_id: ThreadId,
    interrupted_by: RunId,
) -> Result<Thread, StorageError> {
    let mut transaction = pool.begin().await?;

    let thread = lock_thread(&mut transaction, thread_id)
        .await?
        .filter(|thread| thread.status != ThreadStatus::Deleted)
        .ok_or(StorageError::ThreadNotFound)?;

    if thread.status != ThreadStatus::Interrupted || thread.interrupted_by != Some(interrupted_by) {
        return Err(StorageError::ThreadChanged {
            status: thread.status,
            interrupted_by: thread.interrupted_by,
        });
    }

    promote(&mut transaction, thread_id, None).await?;

    let thread = find(&mut transaction, thread_id)
        .await?
        .ok_or(StorageError::ThreadNotFound)?;

    transaction.commit().await?;

    Ok(thread)
}

pub(crate) async fn purge(
    connection: &mut PgConnection,
    thread_ids: &[ThreadId],
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        r#"
            DELETE FROM threads t
            WHERE t.id = ANY($1) AND t.status = 'deleted'
                AND NOT EXISTS (
                    SELECT 1 FROM runs r WHERE r.thread_id = t.id AND r.end_due_at IS NOT NULL
                )
        "#,
        thread_ids as &[ThreadId]
    )
    .execute(connection)
    .await?;

    Ok(())
}

pub(crate) async fn delete(pool: &PgPool, thread_id: ThreadId) -> Result<(), StorageError> {
    let mut transaction = pool.begin().await?;

    let Some(thread) = lock_thread(&mut transaction, thread_id).await? else {
        return Ok(());
    };

    if thread.status == ThreadStatus::Deleted {
        return Ok(());
    }

    let (queued, active): (Vec<_>, Vec<_>) = lock_unended_runs(&mut transaction, thread_id)
        .await?
        .into_iter()
        .partition(|run| run.status == RunStatus::Queued);

    for run in queued.iter().chain(&active) {
        end(
            &mut transaction,
            run,
            Ending::cancelled(CancelReason::Requested),
        )
        .await?;

        if run.status == RunStatus::Running {
            signals::notify(&mut transaction, Channel::Cancels, &run.id.to_string()).await?;
        }
    }

    events::delete_thread_events(&mut transaction, thread_id).await?;

    checkpoints::delete_thread_checkpoints(&mut transaction, thread_id).await?;

    sqlx::query!(
        "UPDATE threads SET status = 'deleted', interrupted_by = NULL WHERE id = $1",
        thread_id as ThreadId
    )
    .execute(&mut *transaction)
    .await?;

    purge(&mut transaction, &[thread_id]).await?;

    transaction.commit().await?;

    Ok(())
}

pub(crate) async fn purge_deleted_threads(pool: &PgPool) -> Result<(), sqlx::Error> {
    let mut transaction = pool.begin().await?;

    let thread_ids = sqlx::query_scalar!(
        r#"
            SELECT t.id AS "id: ThreadId"
            FROM threads t
            WHERE t.status = 'deleted'
                AND NOT EXISTS (
                    SELECT 1 FROM runs r WHERE r.thread_id = t.id AND r.end_due_at IS NOT NULL
                )
            ORDER BY t.id
            FOR UPDATE SKIP LOCKED
        "#
    )
    .fetch_all(&mut *transaction)
    .await?;

    purge(&mut transaction, &thread_ids).await?;

    transaction.commit().await
}
