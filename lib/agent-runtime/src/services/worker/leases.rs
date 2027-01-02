use std::{
    collections::HashMap,
    sync::{Arc, Mutex, MutexGuard, PoisonError},
};

use sqlx::{PgConnection, PgPool};
use tokio::sync::mpsc::{UnboundedReceiver, UnboundedSender, unbounded_channel};
use tokio_util::sync::CancellationToken;

use crate::{
    domain::{CancelReason, Lease, RunId, ThreadId},
    proto::worker::v1::RunAcquired,
    repositories::{
        checkpoints::find_latest_writer,
        runs::{self, ClaimedRun, find, steered},
    },
};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Control {
    Cancel(CancelReason),
    Lost,
}

struct Entry {
    attempt: i32,
    committed: bool,
    sender: UnboundedSender<Control>,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

pub(crate) struct Claim {
    pub lease: Lease,
    pub thread_id: ThreadId,
    pub acquired: RunAcquired,
    pub control: UnboundedReceiver<Control>,
}

async fn acquired(
    connection: &mut PgConnection,
    claimed: ClaimedRun,
) -> Result<RunAcquired, sqlx::Error> {
    let ClaimedRun {
        lease,
        thread_id,
        input,
    } = claimed;

    let run = find(&mut *connection, lease.run_id)
        .await?
        .ok_or(sqlx::Error::RowNotFound)?;
    let resuming = find_latest_writer(&mut *connection, thread_id).await? == Some(lease.run_id);
    let steered = if lease.attempt > 1 {
        steered(&mut *connection, lease.run_id).await?
    } else {
        Vec::new()
    };

    Ok(RunAcquired {
        run: Some(run.into()),
        input,
        resuming,
        steered,
    })
}

#[derive(Clone, Default)]
pub(crate) struct Leases {
    held: Arc<Mutex<HashMap<RunId, Entry>>>,
    dropped: Arc<Mutex<Vec<Lease>>>,
}

impl Leases {
    pub(crate) fn hold(&self, lease: Lease) -> UnboundedReceiver<Control> {
        let (sender, receiver) = unbounded_channel();

        lock(&self.held).insert(
            lease.run_id,
            Entry {
                attempt: lease.attempt,
                committed: false,
                sender,
            },
        );

        receiver
    }

    pub(crate) fn confirm(&self, lease: Lease) {
        if let Some(entry) = lock(&self.held)
            .get_mut(&lease.run_id)
            .filter(|entry| entry.attempt == lease.attempt)
        {
            entry.committed = true;
        }
    }

    pub(crate) fn release(&self, lease: Lease) {
        let mut held = lock(&self.held);

        if held
            .get(&lease.run_id)
            .is_some_and(|entry| entry.attempt == lease.attempt)
        {
            held.remove(&lease.run_id);
        }
    }

    pub(crate) fn lease(&self, run_id: RunId) -> Option<Lease> {
        lock(&self.held).get(&run_id).map(|entry| Lease {
            run_id,
            attempt: entry.attempt,
        })
    }

    pub(crate) fn held(&self) -> Vec<Lease> {
        lock(&self.held)
            .iter()
            .filter(|(_, entry)| entry.committed)
            .map(|(run_id, entry)| Lease {
                run_id: *run_id,
                attempt: entry.attempt,
            })
            .collect()
    }

    pub(crate) fn send(&self, lease: Lease, control: Control) {
        let mut held = lock(&self.held);

        let Some(entry) = held.get(&lease.run_id) else {
            return;
        };

        if entry.attempt != lease.attempt {
            return;
        }

        entry.sender.send(control).ok();

        if control == Control::Lost {
            held.remove(&lease.run_id);
        }
    }

    pub(crate) fn fail_stop(&self) -> usize {
        let mut held = lock(&self.held);
        let mut dropped = lock(&self.dropped);
        let count = held.len();

        for (run_id, entry) in held.drain() {
            entry.sender.send(Control::Lost).ok();
            dropped.push(Lease {
                run_id,
                attempt: entry.attempt,
            });
        }

        count
    }

    pub(crate) fn take_dropped(&self) -> Vec<Lease> {
        std::mem::take(&mut lock(&self.dropped))
    }

    pub(crate) fn drop_again(&self, lease: Lease) {
        lock(&self.dropped).push(lease);
    }

    pub(crate) async fn claim(
        &self,
        pool: &PgPool,
        graph_ids: &[String],
        stopping: &CancellationToken,
    ) -> Result<Option<Claim>, sqlx::Error> {
        let mut transaction = pool.begin().await?;

        let Some(claimed) = runs::claim(&mut transaction, graph_ids).await? else {
            return Ok(None);
        };

        if stopping.is_cancelled() {
            return Ok(None);
        }

        let lease = claimed.lease;
        let thread_id = claimed.thread_id;
        let acquired = acquired(&mut transaction, claimed).await?;

        let control = self.hold(lease);

        if let Err(error) = transaction.commit().await {
            self.release(lease);
            return Err(error);
        }

        self.confirm(lease);

        Ok(Some(Claim {
            lease,
            thread_id,
            acquired,
            control,
        }))
    }
}

#[cfg(test)]
mod tests {
    use uuid::Uuid;

    use super::{CancelReason, Control, Lease, Leases};

    fn lease(n: u128, attempt: i32) -> Lease {
        Lease {
            run_id: Uuid::from_u128(n).to_string().parse().unwrap(),
            attempt,
        }
    }

    #[test]
    fn a_control_reaches_only_the_attempt_that_holds_the_run() {
        let leases = Leases::default();
        let mut control = leases.hold(lease(1, 2));
        leases.confirm(lease(1, 2));

        leases.send(lease(1, 1), Control::Lost);
        leases.send(lease(1, 2), Control::Cancel(CancelReason::Requested));

        assert_eq!(
            control.try_recv().ok(),
            Some(Control::Cancel(CancelReason::Requested))
        );
        assert!(control.try_recv().is_err());
        assert_eq!(leases.held(), vec![lease(1, 2)]);
    }

    #[test]
    fn a_lease_is_renewed_only_once_its_claim_committed() {
        let leases = Leases::default();
        let _control = leases.hold(lease(1, 2));

        leases.confirm(lease(1, 1));

        assert_eq!(leases.held(), Vec::new());
        assert_eq!(leases.lease(lease(1, 2).run_id), Some(lease(1, 2)));

        leases.confirm(lease(1, 2));

        assert_eq!(leases.held(), vec![lease(1, 2)]);
    }

    #[test]
    fn lost_lets_go_of_the_lease() {
        let leases = Leases::default();
        let mut control = leases.hold(lease(1, 1));

        leases.send(lease(1, 1), Control::Lost);

        assert_eq!(control.try_recv().ok(), Some(Control::Lost));
        assert_eq!(leases.lease(lease(1, 1).run_id), None);
    }

    #[test]
    fn fail_stop_drops_every_lease_until_they_are_recovered() {
        let leases = Leases::default();
        let mut first = leases.hold(lease(1, 1));
        let mut second = leases.hold(lease(2, 3));

        assert_eq!(leases.fail_stop(), 2);
        assert_eq!(first.try_recv().ok(), Some(Control::Lost));
        assert_eq!(second.try_recv().ok(), Some(Control::Lost));
        assert_eq!(leases.held(), Vec::new());

        let mut dropped = leases.take_dropped();
        dropped.sort_by_key(|lease| lease.attempt);

        assert_eq!(dropped, vec![lease(1, 1), lease(2, 3)]);
        assert_eq!(leases.take_dropped(), Vec::new());
    }
}
