use axum::{
    Json, Router,
    extract::{State, rejection::JsonRejection},
    routing::post,
};
use serde::Deserialize;
use uuid::Uuid;

use crate::{auth::Harness, state::AppState};

use super::{domain::WikiToken, error::Error, service::Wiki};

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct WikiTokenRequest {
    run_id: Uuid,
    user_id: Uuid,
}

async fn wiki_token(
    State(wiki): State<Wiki>,
    _: Harness,
    request: Result<Json<WikiTokenRequest>, JsonRejection>,
) -> Result<Json<WikiToken>, Error> {
    let Json(WikiTokenRequest { run_id, user_id }) = request?;

    Ok(Json(wiki.issue_token(run_id, user_id).await?))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new().route("/api/wiki-tokens", post(wiki_token))
}
