use axum::{
    Json, Router,
    extract::{
        Path, Query, State,
        rejection::{PathRejection, QueryRejection},
    },
    http::HeaderMap,
    routing::{delete, get},
};
use keycloak_auth::User;
use reqwest::Method;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use uuid::Uuid;

use crate::{
    history::{Error, History, MessagesQuery},
    state::AppState,
};

const RENDERER_CAPABILITIES: &str = "a2ui-renderer-capabilities";

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Status {
    Waiting,
    Allowed,
    Auto,
    Always,
    Denied,
    Replaced,
    Expired,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Approval {
    id: String,
    run_id: String,
    thread_id: Uuid,
    status: Status,
    card: Option<Map<String, Value>>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct ApprovalsQuery {
    thread_id: Uuid,
}

async fn approvals(
    State(history): State<History>,
    user: User,
    headers: HeaderMap,
    query: Result<Query<ApprovalsQuery>, QueryRejection>,
    page: Result<Query<MessagesQuery>, QueryRejection>,
) -> Result<Json<Vec<Approval>>, Error> {
    let Query(query) = query?;
    let Query(page) = page?;

    let mut request = history
        .request(Method::GET, "approvals")
        .query(&[("thread_id", query.thread_id)])
        .query(&page);

    if let Some(capabilities) = headers.get(RENDERER_CAPABILITIES) {
        request = request.header(RENDERER_CAPABILITIES, capabilities);
    }

    Ok(Json(
        history
            .send(&user, request)
            .await
            .map_err(Error::loading_approvals)?,
    ))
}

async fn always_allowed(
    State(history): State<History>,
    user: User,
) -> Result<Json<Vec<String>>, Error> {
    let request = history.request(Method::GET, "approvals/always-allowed");

    Ok(Json(
        history
            .send(&user, request)
            .await
            .map_err(Error::loading_approvals)?,
    ))
}

async fn ask_again(
    State(history): State<History>,
    user: User,
    tool: Result<Path<String>, PathRejection>,
) -> Result<Json<Vec<String>>, Error> {
    let Path(tool) = tool?;

    if !tool
        .chars()
        .all(|letter| letter.is_ascii_alphanumeric() || matches!(letter, '_' | '-'))
    {
        return Err(Error::NotFound);
    }

    let request = history.request(Method::DELETE, &format!("approvals/always-allowed/{tool}"));

    Ok(Json(
        history
            .send(&user, request)
            .await
            .map_err(Error::changing_always_allowed)?,
    ))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/approvals", get(approvals))
        .route("/api/approvals/always-allowed", get(always_allowed))
        .route("/api/approvals/always-allowed/{tool}", delete(ask_again))
}
