use std::{
    collections::HashMap,
    num::NonZeroUsize,
    sync::{
        Arc, Mutex, MutexGuard, PoisonError,
        atomic::{AtomicU64, Ordering},
    },
};

use axum::extract::ws::Utf8Bytes;
use keycloak_auth::User;
use tokio::sync::broadcast;
use tokio_util::sync::CancellationToken;
use uuid::Uuid;

use crate::socket::ServerMessage;

struct Hub {
    events: broadcast::Sender<Utf8Bytes>,
    sockets: HashMap<u64, User>,
    gone: CancellationToken,
}

pub(crate) struct Users {
    hubs: Mutex<HashMap<Uuid, Hub>>,
    next_socket: AtomicU64,
    send_buffer: usize,
    shutdown: CancellationToken,
}

impl Users {
    pub(crate) fn new(send_buffer: NonZeroUsize, shutdown: CancellationToken) -> Self {
        Self {
            hubs: Mutex::default(),
            next_socket: AtomicU64::default(),
            send_buffer: send_buffer.get(),
            shutdown,
        }
    }

    fn hubs(&self) -> MutexGuard<'_, HashMap<Uuid, Hub>> {
        self.hubs.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub(crate) fn join(
        self: &Arc<Self>,
        user: User,
    ) -> (Membership, broadcast::Receiver<Utf8Bytes>) {
        let socket = self.next_socket.fetch_add(1, Ordering::Relaxed);
        let user_id = user.id;
        let mut hubs = self.hubs();

        let hub = hubs.entry(user_id).or_insert_with(|| Hub {
            events: broadcast::channel(self.send_buffer).0,
            sockets: HashMap::new(),
            gone: self.shutdown.child_token(),
        });

        hub.sockets.insert(socket, user);
        let events = hub.events.subscribe();

        let membership = Membership {
            users: Arc::clone(self),
            user_id,
            socket,
        };

        (membership, events)
    }

    pub(crate) fn send(&self, user_id: Uuid, message: &ServerMessage) {
        let Some(text) = message.text() else { return };

        if let Some(hub) = self.hubs().get(&user_id) {
            let _ = hub.events.send(text);
        }
    }

    pub(crate) fn freshest(&self, user_id: Uuid) -> Option<User> {
        self.hubs()
            .get(&user_id)?
            .sockets
            .values()
            .max_by_key(|user| user.expires_at)
            .cloned()
    }

    pub(crate) fn relay_token(&self, user_id: Uuid) -> Option<CancellationToken> {
        Some(self.hubs().get(&user_id)?.gone.child_token())
    }
}

pub(crate) struct Membership {
    users: Arc<Users>,
    user_id: Uuid,
    socket: u64,
}

impl Membership {
    pub(crate) fn refresh(&self, user: User) {
        if let Some(hub) = self.users.hubs().get_mut(&self.user_id) {
            hub.sockets.insert(self.socket, user);
        }
    }
}

impl Drop for Membership {
    fn drop(&mut self) {
        let mut hubs = self.users.hubs();

        let Some(hub) = hubs.get_mut(&self.user_id) else {
            return;
        };

        hub.sockets.remove(&self.socket);

        if hub.sockets.is_empty() {
            hub.gone.cancel();
            hubs.remove(&self.user_id);
        }
    }
}
