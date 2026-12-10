pub mod config;
mod error;
mod history;
mod hub;
pub mod schema;
mod search;
pub mod telemetry;

use std::sync::Arc;

use axum::{Json, Router, routing::get};
use keycloak_auth::Keycloak;
use serde_json::json;
use sqlx::PgPool;
use tower_http::trace::TraceLayer;

use crate::{config::Config, history::History, search::Search};

pub use error::Error;
pub use hub::TOOL_CALL_ID;

/// Builds the service's routes on `pool`, the service's schema. Call it inside a Tokio runtime.
///
/// # Errors
///
/// Fails when the HTTP client or the Keycloak client can't be built.
pub fn app(config: Config, pool: PgPool) -> Result<Router, Error> {
    let Config {
        app,
        auth,
        harness,
        hub,
        search,
        ..
    } = config;
    let client = || reqwest::Client::builder().user_agent(format!("zumi-api/{}", app.version));
    let http = client().timeout(app.request_timeout).build()?;
    let keycloak = Arc::new(Keycloak::new(auth, http.clone())?);
    let health = json!({ "status": "ok", "version": app.version });
    Ok(Router::new()
        .route("/health", get(move || async move { Json(health) }))
        .merge(history::router(History::new(
            Arc::clone(&keycloak),
            http.clone(),
            harness,
        )))
        .merge(hub::router(
            keycloak,
            pool,
            Search::new(client().timeout(search.timeout).build()?, search),
            hub,
        ))
        .layer(TraceLayer::new_for_http()))
}
