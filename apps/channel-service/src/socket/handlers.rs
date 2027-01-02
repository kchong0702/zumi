use std::sync::Arc;

use axum::{
    Router,
    extract::{State, WebSocketUpgrade},
    http::{
        HeaderMap,
        header::{AUTHORIZATION, ORIGIN},
    },
    response::Response,
    routing::get,
};
use tracing::{info, warn};

use super::{
    domain::origin_allowed,
    error::Refused,
    service::{Auth, Sockets, serve},
};

async fn upgrade(
    State(sockets): State<Arc<Sockets>>,
    headers: HeaderMap,
    upgrade: WebSocketUpgrade,
) -> Result<Response, Refused> {
    let auth = if let Some(header) = headers.get(AUTHORIZATION) {
        let header = header.to_str().unwrap_or_default();
        let token = header.strip_prefix("Bearer ").unwrap_or(header);

        let user = sockets.keycloak.verify(token).await.map_err(|error| {
            info!(%error, "refused a socket's token");
            Refused::Unauthorized
        })?;

        Auth::Verified(user)
    } else {
        let permit = Arc::clone(&sockets.unauthenticated)
            .try_acquire_owned()
            .map_err(|_| {
                warn!("refused a socket: too many are waiting to authenticate");
                Refused::Busy
            })?;

        Auth::Pending(permit)
    };

    if !origin_allowed(&headers, &sockets.config.allowed_origins) {
        info!(origin = ?headers.get(ORIGIN), "refused a socket's origin");
        return Err(Refused::Origin);
    }

    Ok(upgrade
        .max_message_size(sockets.config.max_message_bytes.get())
        .on_upgrade(move |socket| {
            let relays = Arc::clone(&sockets.relays);
            relays.track(serve(sockets, socket, auth))
        }))
}

pub(crate) fn router(sockets: Arc<Sockets>) -> Router {
    Router::new().route("/ws", get(upgrade)).with_state(sockets)
}
