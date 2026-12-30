use std::time::Duration;

use sqlx::PgPool;
use time::OffsetDateTime;
use tokio::time::{MissedTickBehavior, interval};
use tracing::warn;

use crate::{
    domain::{Lease, RunId, ThreadId},
    threads::purge,
};

use super::{
    WorkerService,
    close::{Closing, close_lease},
    error::WorkerError,
};

const EVENTS_PRUNED_PER_STATEMENT: i64 = 10_000;

async fn expired(pool: &PgPool, dead_after: Duration) -> Result<Vec<Lease>, sqlx::Error> {
    let expired = sqlx::query!(
        r#"
            SELECT id AS "id: RunId", attempt
            FROM runs
            WHERE status = 'running' AND heartbeat_at < now() - make_interval(secs => $1)
        "#,
        dead_after.as_secs_f64()
    )
    .fetch_all(pool)
    .await?;

    Ok(expired
        .into_iter()
        .map(|run| Lease {
            run_id: run.id,
            attempt: run.attempt,
        })
        .collect())
}

async fn prune_events(
    pool: &PgPool,
    retention: Duration,
    pruned_before: Option<OffsetDateTime>,
) -> Result<OffsetDateTime, sqlx::Error> {
    let cutoff = sqlx::query_scalar!(
        r#"SELECT now() - make_interval(secs => $1) AS "cutoff!""#,
        retention.as_secs_f64()
    )
    .fetch_one(pool)
    .await?;

    loop {
        let pruned = sqlx::query!(
            r#"
                DELETE FROM run_events
                WHERE id IN (
                    SELECT e.id
                    FROM runs r
                    JOIN run_events e ON e.run_id = r.id
                    WHERE r.ended_at >= coalesce($1::timestamptz, '-infinity') AND r.ended_at < $2
                    LIMIT $3
                )
            "#,
            pruned_before,
            cutoff,
            EVENTS_PRUNED_PER_STATEMENT
        )
        .execute(pool)
        .await?
        .rows_affected();

        if pruned < EVENTS_PRUNED_PER_STATEMENT.unsigned_abs() {
            return Ok(cutoff);
        }
    }
}

async fn purge_deleted_threads(pool: &PgPool) -> Result<(), sqlx::Error> {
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

async fn expire_leases(worker: &WorkerService) -> Result<(), WorkerError> {
    for lease in expired(&worker.pool, worker.leases.dead_after).await? {
        close_lease(&worker.pool, lease, Closing::Expire, &[], &worker.leases).await?;
    }

    Ok(())
}

pub(crate) async fn sweep(worker: WorkerService) {
    let mut ticks = interval(worker.leases.sweep_interval);
    ticks.set_missed_tick_behavior(MissedTickBehavior::Delay);
    let mut pruned_before = None;

    loop {
        tokio::select! {
            () = worker.stopping.cancelled() => return,
            _ = ticks.tick() => {}
        }

        if let Err(error) = expire_leases(&worker).await {
            warn!(%error, "failed to take back the expired leases");
        }

        if let Err(error) = purge_deleted_threads(&worker.pool).await {
            warn!(%error, "failed to remove the deleted threads");
        }

        match prune_events(&worker.pool, worker.streams.events_retention, pruned_before).await {
            Ok(cutoff) => pruned_before = Some(cutoff),
            Err(error) => warn!(%error, "failed to delete the events past their retention"),
        }
    }
}
