pub mod config;
mod error;
mod history;
pub mod schema;
pub mod telemetry;

use std::sync::Arc;

use axum::{Json, Router, routing::get};
use keycloak_auth::Keycloak;
use serde_json::json;
use tower_http::trace::TraceLayer;

use crate::{config::Config, history::History};

pub use error::Error;

/// Builds the service's routes. Call it inside a Tokio runtime.
///
/// # Errors
///
/// Fails when the HTTP client or the Keycloak client can't be built.
pub fn app(config: Config) -> Result<Router, Error> {
    let Config {
        app, auth, harness, ..
    } = config;
    let http = reqwest::Client::builder()
        .timeout(app.request_timeout)
        .build()?;
    let keycloak = Arc::new(Keycloak::new(auth, http.clone())?);
    let health = json!({ "status": "ok", "version": app.version });
    Ok(Router::new()
        .route("/health", get(move || async move { Json(health) }))
        .merge(history::router(History::new(keycloak, http, harness)))
        .layer(TraceLayer::new_for_http()))
}
