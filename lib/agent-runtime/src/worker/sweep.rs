use sqlx::PgPool;
use tokio::time::{MissedTickBehavior, interval};
use tokio_util::sync::CancellationToken;
use tracing::warn;

use crate::{
    config::{self, Streams},
    storage::{events::prune_events, runs::expired, threads::purge_deleted_threads},
};

use super::{
    WorkerError,
    close::{Closing, close_lease},
};

async fn expire_leases(pool: &PgPool, settings: &config::Leases) -> Result<(), WorkerError> {
    for lease in expired(pool, settings.dead_after).await? {
        close_lease(pool, lease, Closing::Expire, &[], settings).await?;
    }

    Ok(())
}

pub(crate) async fn sweep(
    pool: PgPool,
    settings: config::Leases,
    streams: Streams,
    stopping: CancellationToken,
) {
    let mut ticks = interval(settings.sweep_interval);
    ticks.set_missed_tick_behavior(MissedTickBehavior::Delay);
    let mut pruned_before = None;

    loop {
        tokio::select! {
            () = stopping.cancelled() => return,
            _ = ticks.tick() => {}
        }

        if let Err(error) = expire_leases(&pool, &settings).await {
            warn!(%error, "failed to take back the expired leases");
        }

        if let Err(error) = purge_deleted_threads(&pool).await {
            warn!(%error, "failed to remove the deleted threads");
        }

        match prune_events(&pool, streams.events_retention, pruned_before).await {
            Ok(cutoff) => pruned_before = Some(cutoff),
            Err(error) => warn!(%error, "failed to delete the events past their retention"),
        }
    }
}
