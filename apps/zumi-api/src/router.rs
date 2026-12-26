use axum::{Json, Router, routing::get};
use serde_json::{Value, json};
use telemetry::{OtelAxumLayer, http_metrics};

use crate::{auth, history, state::AppState};

async fn health() -> Json<Value> {
    Json(json!({ "status": "ok", "version": env!("CARGO_PKG_VERSION") }))
}

pub(crate) fn router(state: AppState, mcp: Router<AppState>) -> Router {
    Router::new()
        .route("/health", get(health))
        .merge(auth::router())
        .merge(history::router())
        .merge(mcp)
        .layer(http_metrics())
        .layer(OtelAxumLayer::default())
        .with_state(state)
}
