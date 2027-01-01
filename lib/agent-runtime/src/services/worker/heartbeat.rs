use sqlx::PgPool;
use tokio::{
    sync::watch,
    time::{Instant, MissedTickBehavior, interval, sleep, sleep_until, timeout},
};
use tokio_util::sync::CancellationToken;
use tracing::warn;

use crate::{config, repositories::runs::renew};

use super::{
    Control, Leases,
    close::{Closing, close_lease},
};

async fn recover(pool: &PgPool, leases: &Leases, settings: &config::Leases) {
    for lease in leases.take_dropped() {
        let recovered = close_lease(pool, lease, Closing::Recover, &[], settings).await;

        if let Err(error) = recovered {
            warn!(%error, run_id = %lease.run_id, "failed to hand back a dropped lease");
            leases.drop_again(lease);
        }
    }
}

pub(crate) async fn renew_leases(
    pool: PgPool,
    leases: Leases,
    settings: config::Leases,
    stopping: CancellationToken,
    renewed: watch::Sender<Instant>,
) {
    let mut ticks = interval(settings.heartbeat);
    ticks.set_missed_tick_behavior(MissedTickBehavior::Delay);

    loop {
        tokio::select! {
            () = stopping.cancelled() => return,
            _ = ticks.tick() => {}
        }

        let started = Instant::now();
        let held = leases.held();

        match timeout(settings.heartbeat, renew(&pool, &held)).await {
            Ok(Ok(renewals)) => {
                renewed.send_replace(started);

                for lease in held {
                    match renewals.get(&lease.run_id) {
                        Some(Some(reason)) => leases.send(lease, Control::Cancel(*reason)),
                        Some(None) => {}
                        None => leases.send(lease, Control::Lost),
                    }
                }

                recover(&pool, &leases, &settings).await;
            }
            Ok(Err(error)) => warn!(%error, "failed to renew the leases"),
            Err(_) => warn!("renewing the leases took longer than leases.heartbeat"),
        }
    }
}

pub(crate) async fn fail_stop(
    leases: Leases,
    settings: config::Leases,
    stopping: CancellationToken,
    mut renewed: watch::Receiver<Instant>,
) {
    let window = settings.dead_after.saturating_sub(settings.heartbeat);

    loop {
        let deadline = *renewed.borrow_and_update() + window;

        tokio::select! {
            () = stopping.cancelled() => return,
            changed = renewed.changed() => {
                if changed.is_err() {
                    return;
                }
            }
            () = sleep_until(deadline) => {
                let dropped = leases.fail_stop();

                if dropped > 0 {
                    warn!(dropped, "the leases were not renewed in time, so their workers were told to stop");
                }

                tokio::select! {
                    () = stopping.cancelled() => return,
                    changed = renewed.changed() => {
                        if changed.is_err() {
                            return;
                        }
                    }
                    () = sleep(settings.heartbeat) => {}
                }
            }
        }
    }
}
