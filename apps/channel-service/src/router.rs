use std::sync::Arc;

use axum::{Json, Router, routing::get};
use serde_json::{Value, json};
use telemetry::{OtelAxumLayer, http_metrics};

use crate::socket::{self, Sockets};

async fn health() -> Json<Value> {
    Json(json!({ "status": "ok", "version": env!("CARGO_PKG_VERSION") }))
}

pub(crate) fn router(sockets: Arc<Sockets>) -> Router {
    Router::new()
        .route("/health", get(health))
        .route("/ws", get(socket::upgrade))
        .layer(http_metrics())
        .layer(OtelAxumLayer::default().filter(|path| path != "/ws"))
        .with_state(sockets)
}
