pub mod config;
mod error;
mod harness;
pub mod relay;
pub mod runs;
mod socket;
pub mod telemetry;
mod users;

use std::sync::Arc;

use axum::{Json, Router, routing::get};
use keycloak_auth::Keycloak;
use serde_json::json;
use tokio::sync::Semaphore;
use tokio_util::sync::CancellationToken;
use tower_http::trace::TraceLayer;

use crate::{config::Config, relay::Relays, runs::Runs, socket::Sockets, users::Users};

pub use error::Error;

/// Builds the service's routes and the relays they start. Call it inside a Tokio runtime.
///
/// # Errors
///
/// Fails when the HTTP client or the Keycloak client can't be built.
pub fn app(config: Config, runs: Runs) -> Result<(Router, Arc<Relays>), Error> {
    let Config {
        app,
        auth,
        harness,
        relay,
        websocket,
        ..
    } = config;
    let http = reqwest::Client::builder()
        .connect_timeout(app.header_timeout)
        .read_timeout(harness.idle_timeout)
        .build()?;
    let keycloak = Arc::new(Keycloak::new(auth, http.clone())?);
    let shutdown = CancellationToken::new();
    let users = Arc::new(Users::new(websocket.send_buffer, shutdown.clone()));
    let relays = Arc::new(Relays::new(
        http,
        Arc::clone(&keycloak),
        runs.clone(),
        Arc::clone(&users),
        &harness,
        relay,
        shutdown.clone(),
    ));
    let sockets = Sockets {
        unauthenticated: Arc::new(Semaphore::new(websocket.max_unauthenticated.get())),
        config: websocket,
        agent: harness.agent,
        cancel_timeout: harness.cancel_timeout,
        keycloak,
        users,
        relays: Arc::clone(&relays),
        runs,
        shutdown,
    };
    let health = json!({ "status": "ok", "version": app.version });
    let router = Router::new()
        .route("/health", get(move || async move { Json(health) }))
        .layer(TraceLayer::new_for_http())
        .route("/ws", get(socket::upgrade))
        .with_state(Arc::new(sockets));
    Ok((router, relays))
}
