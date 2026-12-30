use std::collections::HashMap;

use sqlx::PgPool;
use tokio::{
    sync::watch,
    time::{Instant, MissedTickBehavior, interval, sleep, sleep_until, timeout},
};
use tracing::warn;

use crate::domain::{CancelReason, Lease, RunId};

use super::{
    WorkerService,
    close::{Closing, close_lease},
    registry::Control,
};

async fn renew(
    pool: &PgPool,
    leases: &[Lease],
) -> Result<HashMap<RunId, Option<CancelReason>>, sqlx::Error> {
    let run_ids: Vec<RunId> = leases.iter().map(|lease| lease.run_id).collect();
    let attempts: Vec<i32> = leases.iter().map(|lease| lease.attempt).collect();

    let renewed = sqlx::query!(
        r#"
            UPDATE runs
            SET heartbeat_at = now()
            WHERE id IN (
                SELECT r.id
                FROM runs r
                JOIN unnest($1::uuid[], $2::int4[]) AS l (id, attempt)
                    ON l.id = r.id AND l.attempt = r.attempt
                WHERE r.status = 'running'
                ORDER BY r.id
                FOR NO KEY UPDATE OF r
            )
            RETURNING id AS "id: RunId", cancel_reason AS "cancel_reason: CancelReason"
        "#,
        &run_ids as &[RunId],
        &attempts
    )
    .fetch_all(pool)
    .await?;

    Ok(renewed
        .into_iter()
        .map(|run| (run.id, run.cancel_reason))
        .collect())
}

async fn recover(worker: &WorkerService) {
    for lease in worker.registry.take_dropped() {
        let recovered =
            close_lease(&worker.pool, lease, Closing::Recover, &[], &worker.leases).await;

        if let Err(error) = recovered {
            warn!(%error, run_id = %lease.run_id, "failed to hand back a dropped lease");
            worker.registry.drop_again(lease);
        }
    }
}

pub(crate) async fn renew_leases(worker: WorkerService, renewed: watch::Sender<Instant>) {
    let mut ticks = interval(worker.leases.heartbeat);
    ticks.set_missed_tick_behavior(MissedTickBehavior::Delay);

    loop {
        tokio::select! {
            () = worker.stopping.cancelled() => return,
            _ = ticks.tick() => {}
        }

        let started = Instant::now();
        let leases = worker.registry.held();

        match timeout(worker.leases.heartbeat, renew(&worker.pool, &leases)).await {
            Ok(Ok(renewals)) => {
                renewed.send_replace(started);

                for lease in leases {
                    match renewals.get(&lease.run_id) {
                        Some(Some(reason)) => worker.registry.send(lease, Control::Cancel(*reason)),
                        Some(None) => {}
                        None => worker.registry.send(lease, Control::Lost),
                    }
                }

                recover(&worker).await;
            }
            Ok(Err(error)) => warn!(%error, "failed to renew the leases"),
            Err(_) => warn!("renewing the leases took longer than leases.heartbeat"),
        }
    }
}

pub(crate) async fn fail_stop(worker: WorkerService, mut renewed: watch::Receiver<Instant>) {
    let window = worker
        .leases
        .dead_after
        .saturating_sub(worker.leases.heartbeat);

    loop {
        let deadline = *renewed.borrow_and_update() + window;

        tokio::select! {
            () = worker.stopping.cancelled() => return,
            changed = renewed.changed() => {
                if changed.is_err() {
                    return;
                }
            }
            () = sleep_until(deadline) => {
                let dropped = worker.registry.fail_stop();

                if dropped > 0 {
                    warn!(dropped, "the leases were not renewed in time, so their workers were told to stop");
                }

                tokio::select! {
                    () = worker.stopping.cancelled() => return,
                    changed = renewed.changed() => {
                        if changed.is_err() {
                            return;
                        }
                    }
                    () = sleep(worker.leases.heartbeat) => {}
                }
            }
        }
    }
}
