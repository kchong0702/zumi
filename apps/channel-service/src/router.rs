use axum::{Json, Router, routing::get};
use serde_json::{Value, json};
use telemetry::{OtelAxumLayer, http_metrics};

async fn health() -> Json<Value> {
    Json(json!({ "status": "ok", "version": env!("CARGO_PKG_VERSION") }))
}

pub fn router() -> Router {
    Router::new()
        .route("/health", get(health))
        .layer(http_metrics())
        .layer(OtelAxumLayer::default())
}
