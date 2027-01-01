use sqlx::PgConnection;

use crate::{
    domain::{CancelReason, Ending, MultitaskStrategy, RunId, RunStatus, ThreadId, ThreadStatus},
    repositories::{
        runs::{LockedRun, lock_next_queued, request_stop, set_ended, set_pending, set_queued},
        threads::set_thread,
    },
};

pub(crate) async fn start(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    run_id: RunId,
    graph_id: &str,
) -> Result<(), sqlx::Error> {
    set_pending(connection, run_id, graph_id).await?;

    set_thread(connection, thread_id, ThreadStatus::Busy, None).await
}

pub(crate) async fn promote(
    connection: &mut PgConnection,
    thread_id: ThreadId,
    paused_by: Option<RunId>,
) -> Result<(), sqlx::Error> {
    let head = lock_next_queued(connection, thread_id).await?;

    match (head, paused_by) {
        (Some(head), None) => start(connection, thread_id, head.id, &head.graph_id).await,
        (Some(head), Some(_)) if head.multitask_strategy == MultitaskStrategy::Interrupt => {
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

pub(crate) async fn end(
    connection: &mut PgConnection,
    run: &LockedRun,
    ending: Ending,
) -> Result<(), sqlx::Error> {
    let ended = set_ended(connection, run, &ending).await?;

    if ended && run.status.is_active() {
        let paused_by = (ending.status == RunStatus::Interrupted).then_some(run.id);

        promote(connection, run.thread_id, paused_by).await?;
    }

    Ok(())
}

pub(crate) async fn step_aside(
    connection: &mut PgConnection,
    run: &LockedRun,
) -> Result<(), sqlx::Error> {
    set_queued(connection, run.id).await?;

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
