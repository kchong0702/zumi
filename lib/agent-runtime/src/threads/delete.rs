use sqlx::{PgConnection, PgPool};

use crate::{
    checkpoints,
    domain::{CancelReason, RunStatus, ThreadId, ThreadStatus},
    runs::{Ending, end, lock_thread, lock_unended_runs},
    signals::{self, Channel},
};

use super::error::ThreadsError;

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

pub(crate) async fn delete(pool: &PgPool, thread_id: ThreadId) -> Result<(), ThreadsError> {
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

    sqlx::query!(
        "DELETE FROM run_events WHERE run_id IN (SELECT id FROM runs WHERE thread_id = $1)",
        thread_id as ThreadId
    )
    .execute(&mut *transaction)
    .await?;

    checkpoints::delete_thread(&mut transaction, thread_id).await?;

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
