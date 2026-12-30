use sqlx::PgConnection;

use crate::{
    domain::{CancelReason, RunId, RunStatus},
    signals::{self, Channel},
};

use super::queue::{LockedRun, promote};

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Ending {
    pub status: RunStatus,
    pub cancel_reason: Option<CancelReason>,
    pub taken_by: Option<RunId>,
    pub error_code: Option<String>,
    pub error: Option<String>,
    pub result: Option<Vec<u8>>,
}

impl Ending {
    pub(crate) fn cancelled(reason: CancelReason) -> Self {
        Self {
            status: RunStatus::Cancelled,
            cancel_reason: Some(reason),
            taken_by: None,
            error_code: None,
            error: None,
            result: None,
        }
    }
}

pub(crate) async fn end(
    connection: &mut PgConnection,
    run: &LockedRun,
    ending: Ending,
) -> Result<(), sqlx::Error> {
    let ended = sqlx::query!(
        r#"
            UPDATE runs
            SET status = $2,
                cancel_reason = CASE
                    WHEN $2 <> 'cancelled' THEN NULL
                    WHEN $4::uuid IS NOT NULL THEN $3
                    ELSE coalesce(cancel_reason, $3)
                END,
                taken_by = $4,
                error_code = $5,
                error = $6,
                result = $7,
                heartbeat_at = NULL,
                ended_at = now(),
                end_due_at = now()
            WHERE id = $1 AND status IN ('queued', 'pending', 'running')
        "#,
        run.id as RunId,
        ending.status as RunStatus,
        ending.cancel_reason as Option<CancelReason>,
        ending.taken_by as Option<RunId>,
        ending.error_code,
        ending.error,
        ending.result
    )
    .execute(&mut *connection)
    .await?
    .rows_affected();

    if ended == 0 {
        return Ok(());
    }

    signals::notify(connection, Channel::Ends, &run.graph_id).await?;
    signals::notify(connection, Channel::Events, &run.id.to_string()).await?;

    if run.status.is_active() {
        let paused_by = (ending.status == RunStatus::Interrupted).then_some(run.id);

        promote(connection, run.thread_id, paused_by).await?;
    }

    Ok(())
}
