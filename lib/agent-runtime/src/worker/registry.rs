use std::{
    collections::HashMap,
    sync::{Arc, Mutex, MutexGuard, PoisonError},
};

use tokio::sync::mpsc::{UnboundedReceiver, UnboundedSender, unbounded_channel};

use crate::domain::{CancelReason, Lease, RunId};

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

#[derive(Default)]
struct Leases {
    held: HashMap<RunId, Entry>,
    dropped: Vec<Lease>,
}

#[derive(Clone, Default)]
pub(crate) struct Registry {
    leases: Arc<Mutex<Leases>>,
}

impl Registry {
    fn lock(&self) -> MutexGuard<'_, Leases> {
        self.leases.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub(crate) fn hold(&self, lease: Lease) -> UnboundedReceiver<Control> {
        let (sender, receiver) = unbounded_channel();

        self.lock().held.insert(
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
        if let Some(entry) = self
            .lock()
            .held
            .get_mut(&lease.run_id)
            .filter(|entry| entry.attempt == lease.attempt)
        {
            entry.committed = true;
        }
    }

    pub(crate) fn release(&self, lease: Lease) {
        let mut leases = self.lock();

        if leases
            .held
            .get(&lease.run_id)
            .is_some_and(|entry| entry.attempt == lease.attempt)
        {
            leases.held.remove(&lease.run_id);
        }
    }

    pub(crate) fn lease(&self, run_id: RunId) -> Option<Lease> {
        self.lock().held.get(&run_id).map(|entry| Lease {
            run_id,
            attempt: entry.attempt,
        })
    }

    pub(crate) fn held(&self) -> Vec<Lease> {
        self.lock()
            .held
            .iter()
            .filter(|(_, entry)| entry.committed)
            .map(|(run_id, entry)| Lease {
                run_id: *run_id,
                attempt: entry.attempt,
            })
            .collect()
    }

    pub(crate) fn send(&self, lease: Lease, control: Control) {
        let mut leases = self.lock();

        let Some(entry) = leases.held.get(&lease.run_id) else {
            return;
        };

        if entry.attempt != lease.attempt {
            return;
        }

        entry.sender.send(control).ok();

        if control == Control::Lost {
            leases.held.remove(&lease.run_id);
        }
    }

    pub(crate) fn fail_stop(&self) -> usize {
        let mut leases = self.lock();
        let held: Vec<_> = leases.held.drain().collect();
        let count = held.len();

        for (run_id, entry) in held {
            entry.sender.send(Control::Lost).ok();
            leases.dropped.push(Lease {
                run_id,
                attempt: entry.attempt,
            });
        }

        count
    }

    pub(crate) fn take_dropped(&self) -> Vec<Lease> {
        std::mem::take(&mut self.lock().dropped)
    }

    pub(crate) fn drop_again(&self, lease: Lease) {
        self.lock().dropped.push(lease);
    }
}

#[cfg(test)]
mod tests {
    use uuid::Uuid;

    use super::{CancelReason, Control, Lease, Registry};

    fn lease(n: u128, attempt: i32) -> Lease {
        Lease {
            run_id: Uuid::from_u128(n).to_string().parse().unwrap(),
            attempt,
        }
    }

    #[test]
    fn a_control_reaches_only_the_attempt_that_holds_the_run() {
        let registry = Registry::default();
        let mut control = registry.hold(lease(1, 2));
        registry.confirm(lease(1, 2));

        registry.send(lease(1, 1), Control::Lost);
        registry.send(lease(1, 2), Control::Cancel(CancelReason::Requested));

        assert_eq!(
            control.try_recv().ok(),
            Some(Control::Cancel(CancelReason::Requested))
        );
        assert!(control.try_recv().is_err());
        assert_eq!(registry.held(), vec![lease(1, 2)]);
    }

    #[test]
    fn a_lease_is_renewed_only_once_its_claim_committed() {
        let registry = Registry::default();
        let _control = registry.hold(lease(1, 2));

        registry.confirm(lease(1, 1));

        assert_eq!(registry.held(), Vec::new());
        assert_eq!(registry.lease(lease(1, 2).run_id), Some(lease(1, 2)));

        registry.confirm(lease(1, 2));

        assert_eq!(registry.held(), vec![lease(1, 2)]);
    }

    #[test]
    fn lost_lets_go_of_the_lease() {
        let registry = Registry::default();
        let mut control = registry.hold(lease(1, 1));

        registry.send(lease(1, 1), Control::Lost);

        assert_eq!(control.try_recv().ok(), Some(Control::Lost));
        assert_eq!(registry.lease(lease(1, 1).run_id), None);
    }

    #[test]
    fn fail_stop_drops_every_lease_until_they_are_recovered() {
        let registry = Registry::default();
        let mut first = registry.hold(lease(1, 1));
        let mut second = registry.hold(lease(2, 3));

        assert_eq!(registry.fail_stop(), 2);
        assert_eq!(first.try_recv().ok(), Some(Control::Lost));
        assert_eq!(second.try_recv().ok(), Some(Control::Lost));
        assert_eq!(registry.held(), Vec::new());

        let mut dropped = registry.take_dropped();
        dropped.sort_by_key(|lease| lease.attempt);

        assert_eq!(dropped, vec![lease(1, 1), lease(2, 3)]);
        assert_eq!(registry.take_dropped(), Vec::new());
    }
}
