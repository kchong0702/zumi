use std::sync::Arc;

use axum::{
    Json, Router,
    extract::{
        Path, Query, State,
        rejection::{PathRejection, QueryRejection},
    },
    routing::{delete, get},
};
use keycloak_auth::User;
use reqwest::Method;
use serde::Deserialize;
use uuid::Uuid;

use crate::{
    clients::harness::{Error, Harness},
    history::MessagesQuery,
    preferences::{self, Preferences},
    state::AppState,
};

use super::domain::Approval;

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct ApprovalsQuery {
    thread_id: Uuid,
}

async fn approvals(
    State(harness): State<Arc<Harness>>,
    user: User,
    query: Result<Query<ApprovalsQuery>, QueryRejection>,
    page: Result<Query<MessagesQuery>, QueryRejection>,
) -> Result<Json<Vec<Approval>>, Error> {
    let Query(query) = query?;
    let Query(page) = page?;

    let request = harness
        .request(Method::GET, "approvals")
        .query(&[("thread_id", query.thread_id)])
        .query(&page);

    Ok(Json(
        harness
            .send(&user, request)
            .await
            .map_err(Error::loading_approvals)?,
    ))
}

async fn always_allowed(
    State(preferences): State<Preferences>,
    user: User,
) -> Result<Json<Vec<String>>, preferences::Error> {
    let settings = preferences
        .settings(user.id)
        .await
        .map_err(preferences::Error::loading_approvals)?;

    Ok(Json(settings.always_allowed_tools))
}

async fn ask_again(
    State(preferences): State<Preferences>,
    user: User,
    tool: Result<Path<String>, PathRejection>,
) -> Result<Json<Vec<String>>, preferences::Error> {
    let Path(tool) = tool?;

    if !tool
        .chars()
        .all(|letter| letter.is_ascii_alphanumeric() || matches!(letter, '_' | '-'))
    {
        return Err(preferences::Error::NotFound);
    }

    let settings = preferences
        .change(user.id, |saved| saved.ask_again(&tool))
        .await
        .map_err(preferences::Error::changing_always_allowed)?;

    Ok(Json(settings.always_allowed_tools))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/approvals", get(approvals))
        .route("/api/approvals/always-allowed", get(always_allowed))
        .route("/api/approvals/always-allowed/{tool}", delete(ask_again))
}
