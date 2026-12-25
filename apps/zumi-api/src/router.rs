use axum::{Json, Router, routing::get};
use serde_json::{Value, json};
use telemetry::{http_metrics, request_span};
use tower_http::trace::TraceLayer;

async fn health() -> Json<Value> {
    Json(json!({ "status": "ok", "version": env!("CARGO_PKG_VERSION") }))
}

pub fn router() -> Router {
    Router::new()
        .route("/health", get(health))
        .layer(TraceLayer::new_for_http().make_span_with(request_span))
        .layer(http_metrics())
}
