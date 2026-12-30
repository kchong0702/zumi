use sqlx::{PgConnection, PgPool};

use crate::{
    domain::{CancelReason, Lease, RunId, RunStatus, ThreadId},
    proto::{Event, TakenRun},
    runs::{Ending, LockedRun, end, lock_thread},
};

use super::writes::{fence, insert_events};

pub(crate) async fn steered(
    connection: &mut PgConnection,
    run_id: RunId,
) -> Result<Vec<TakenRun>, sqlx::Error> {
    let taken = sqlx::query!(
        r#"
            SELECT id AS "id: RunId", input
            FROM runs
            WHERE taken_by = $1
            ORDER BY created_at, id
        "#,
        run_id as RunId
    )
    .fetch_all(connection)
    .await?;

    Ok(taken
        .into_iter()
        .map(|run| TakenRun {
            run_id: run.id.to_string(),
            input: run.input,
        })
        .collect())
}

pub(crate) async fn take_steers(
    pool: &PgPool,
    lease: Lease,
    thread_id: ThreadId,
    events: &[Event],
) -> Result<Option<Vec<TakenRun>>, sqlx::Error> {
    let mut transaction = pool.begin().await?;

    lock_thread(&mut transaction, thread_id).await?;

    let Some(cancel_reason) = fence(&mut transaction, lease).await? else {
        return Ok(None);
    };

    insert_events(&mut transaction, lease, events).await?;

    if cancel_reason.is_some() {
        transaction.commit().await?;

        return Ok(Some(Vec::new()));
    }

    let steers = sqlx::query!(
        r#"
            SELECT id AS "id: RunId", graph_id, input
            FROM runs
            WHERE id IN (
                SELECT id FROM runs
                WHERE thread_id = $1 AND status = 'queued' AND multitask_strategy = 'steer'
                ORDER BY id
                FOR NO KEY UPDATE
            )
            ORDER BY created_at, id
        "#,
        thread_id as ThreadId
    )
    .fetch_all(&mut *transaction)
    .await?;

    let mut taken = Vec::with_capacity(steers.len());

    for steer in steers {
        let run = LockedRun {
            id: steer.id,
            thread_id,
            graph_id: steer.graph_id,
            status: RunStatus::Queued,
            yields: false,
        };

        end(
            &mut transaction,
            &run,
            Ending {
                taken_by: Some(lease.run_id),
                ..Ending::cancelled(CancelReason::Taken)
            },
        )
        .await?;

        taken.push(TakenRun {
            run_id: steer.id.to_string(),
            input: steer.input,
        });
    }

    transaction.commit().await?;

    Ok(Some(taken))
}
