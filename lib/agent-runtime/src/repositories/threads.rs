use sqlx::PgConnection;

use crate::domain::{RunId, Thread, ThreadId, ThreadStatus};

#[derive(Debug, Clone, Copy)]
pub(crate) struct LockedThread {
    pub id: ThreadId,
    pub status: ThreadStatus,
    pub interrupted_by: Option<RunId>,
}

#[derive(Debug, Clone, Copy)]
pub(crate) struct SharedThread {
    pub status: ThreadStatus,
    pub active_run_id: Option<RunId>,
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

pub(crate) async fn lock_thread_shared(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Option<SharedThread>, sqlx::Error> {
    sqlx::query_as!(
        SharedThread,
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

pub(crate) async fn find(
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

pub(crate) async fn lock_deleted_threads(
    connection: &mut PgConnection,
    run_ids: &[RunId],
) -> Result<Vec<ThreadId>, sqlx::Error> {
    sqlx::query_scalar!(
        r#"
            SELECT t.id AS "id: ThreadId"
            FROM threads t
            WHERE t.status = 'deleted'
                AND t.id IN (SELECT r.thread_id FROM runs r WHERE r.id = ANY($1))
            ORDER BY t.id
            FOR UPDATE
        "#,
        run_ids as &[RunId]
    )
    .fetch_all(connection)
    .await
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

pub(crate) async fn mark_deleted(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "UPDATE threads SET status = 'deleted', interrupted_by = NULL WHERE id = $1",
        thread_id as ThreadId
    )
    .execute(connection)
    .await?;

    Ok(())
}

pub(crate) async fn lock_purgeable_threads(
    connection: &mut PgConnection,
) -> Result<Vec<ThreadId>, sqlx::Error> {
    sqlx::query_scalar!(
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
    .fetch_all(connection)
    .await
}
