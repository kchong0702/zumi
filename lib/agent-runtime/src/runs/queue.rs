use sqlx::PgConnection;

use crate::{
    domain::{CancelReason, MultitaskStrategy, RunId, RunStatus, ThreadId, ThreadStatus},
    signals::{self, Channel},
};

use super::end::{Ending, end};

#[derive(Debug, Clone, Copy)]
pub(crate) struct LockedThread {
    pub id: ThreadId,
    pub status: ThreadStatus,
    pub interrupted_by: Option<RunId>,
}

#[derive(Debug, Clone)]
pub(crate) struct LockedRun {
    pub id: RunId,
    pub thread_id: ThreadId,
    pub graph_id: String,
    pub status: RunStatus,
    pub yields: bool,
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

pub(crate) async fn lock_run(
    connection: &mut PgConnection,
    run_id: RunId,
) -> Result<Option<LockedRun>, sqlx::Error> {
    sqlx::query_as!(
        LockedRun,
        r#"
            SELECT id AS "id: RunId", thread_id AS "thread_id: ThreadId", graph_id,
                status AS "status: RunStatus", yields
            FROM runs
            WHERE id = $1
            FOR NO KEY UPDATE
        "#,
        run_id as RunId
    )
    .fetch_optional(connection)
    .await
}

pub(crate) async fn lock_active_run(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Option<LockedRun>, sqlx::Error> {
    sqlx::query_as!(
        LockedRun,
        r#"
            SELECT id AS "id: RunId", thread_id AS "thread_id: ThreadId", graph_id,
                status AS "status: RunStatus", yields
            FROM runs
            WHERE thread_id = $1 AND status IN ('pending', 'running')
            FOR NO KEY UPDATE
        "#,
        thread_id as ThreadId
    )
    .fetch_optional(connection)
    .await
}

pub(crate) async fn lock_unended_runs(
    connection: &mut PgConnection,
    thread_id: ThreadId,
) -> Result<Vec<LockedRun>, sqlx::Error> {
    sqlx::query_as!(
        LockedRun,
        r#"
            SELECT id AS "id: RunId", thread_id AS "thread_id: ThreadId", graph_id,
                status AS "status: RunStatus", yields
            FROM runs
            WHERE thread_id = $1 AND status IN ('queued', 'pending', 'running')
            ORDER BY id
            FOR NO KEY UPDATE
        "#,
        thread_id as ThreadId
    )
    .fetch_all(connection)
    .await
}

async fn set_thread(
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

pub(crate) async fn start(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    run_id: RunId,
    graph_id: &str,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        "UPDATE runs SET status = 'pending' WHERE id = $1",
        run_id as RunId
    )
    .execute(&mut *connection)
    .await?;

    set_thread(connection, thread_id, ThreadStatus::Busy, None).await?;

    signals::notify(connection, Channel::Pending, graph_id).await?;
    signals::notify(connection, Channel::Events, &run_id.to_string()).await
}

pub(crate) async fn promote(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    paused_by: Option<RunId>,
) -> Result<(), sqlx::Error> {
    let head = sqlx::query!(
        r#"
            SELECT id AS "id: RunId", graph_id,
                multitask_strategy AS "multitask_strategy: MultitaskStrategy"
            FROM runs
            WHERE thread_id = $1 AND status = 'queued'
            ORDER BY multitask_strategy = 'now' DESC, yields, created_at, id
            LIMIT 1
            FOR NO KEY UPDATE
        "#,
        thread_id as ThreadId
    )
    .fetch_optional(&mut *connection)
    .await?;

    match (head, paused_by) {
        (Some(head), None) => start(connection, thread_id, head.id, &head.graph_id).await,
        (Some(head), Some(_)) if head.multitask_strategy == MultitaskStrategy::Now => {
            start(connection, thread_id, head.id, &head.graph_id).await
        }
        (_, Some(paused_by)) => {
            set_thread(
                connection,
                thread_id,
                ThreadStatus::Interrupted,
                Some(paused_by),
            )
            .await
        }
        (None, None) => set_thread(connection, thread_id, ThreadStatus::Idle, None).await,
    }
}

pub(crate) async fn request_stop(
    connection: &mut PgConnection,
    run_id: RunId,
    reason: CancelReason,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        r#"
            UPDATE runs
            SET cancel_reason = CASE
                WHEN $2 = 'requested' THEN $2
                ELSE coalesce(cancel_reason, $2)
            END
            WHERE id = $1
        "#,
        run_id as RunId,
        reason as CancelReason
    )
    .execute(&mut *connection)
    .await?;

    signals::notify(connection, Channel::Cancels, &run_id.to_string()).await
}

pub(crate) async fn step_aside(
    connection: &mut PgConnection,
    run: &LockedRun,
) -> Result<(), sqlx::Error> {
    sqlx::query!(
        r#"
            UPDATE runs
            SET status = 'queued', heartbeat_at = NULL, cancel_reason = NULL,
                drains = drains + CASE WHEN status = 'running' THEN 1 ELSE 0 END
            WHERE id = $1
        "#,
        run.id as RunId
    )
    .execute(&mut *connection)
    .await?;

    signals::notify(connection, Channel::Events, &run.id.to_string()).await?;

    promote(connection, run.thread_id, None).await
}

pub(crate) async fn supersede(
    connection: &mut PgConnection,
    active: &LockedRun,
) -> Result<(), sqlx::Error> {
    match active.status {
        RunStatus::Pending if active.yields => step_aside(connection, active).await,
        RunStatus::Pending => {
            end(
                connection,
                active,
                Ending::cancelled(CancelReason::Superseded),
            )
            .await
        }
        _ => request_stop(connection, active.id, CancelReason::Superseded).await,
    }
}
