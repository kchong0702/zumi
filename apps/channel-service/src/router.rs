use axum::{Json, Router, routing::get};
use serde_json::{Value, json};
use tower_http::trace::{DefaultMakeSpan, TraceLayer};
use tracing::Level;

async fn health() -> Json<Value> {
    Json(json!({ "status": "ok", "version": env!("CARGO_PKG_VERSION") }))
}

pub fn router() -> Router {
    Router::new()
        .route("/health", get(health))
        .layer(TraceLayer::new_for_http().make_span_with(DefaultMakeSpan::new().level(Level::INFO)))
}
