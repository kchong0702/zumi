use axum::{Json, Router, routing::get};
use serde_json::{Value, json};
use telemetry::{OtelAxumLayer, http_metrics};

use crate::{
    approvals, auth, experiments, history, learner, marketplace, preferences, schedules, sources,
    state::AppState, uploads, usage, wiki,
};

async fn health() -> Json<Value> {
    Json(json!({ "status": "ok", "version": env!("CARGO_PKG_VERSION") }))
}

pub(crate) fn router(
    state: AppState,
    mcp: Router<AppState>,
    max_source_bytes: usize,
    max_upload_bytes: usize,
) -> Router {
    Router::new()
        .route("/health", get(health))
        .merge(auth::router())
        .merge(history::router())
        .merge(preferences::router())
        .merge(schedules::router())
        .merge(marketplace::router())
        .merge(wiki::router())
        .merge(sources::router(max_source_bytes))
        .merge(uploads::router(max_upload_bytes))
        .merge(experiments::router())
        .merge(learner::router())
        .merge(approvals::router())
        .merge(usage::router())
        .merge(mcp)
        .layer(http_metrics())
        .layer(OtelAxumLayer::default())
        .with_state(state)
}
