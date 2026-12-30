use std::sync::Arc;

use axum::{
    Json, Router,
    extract::{
        Path, Query, State,
        rejection::{JsonRejection, PathRejection, QueryRejection},
    },
    routing::get,
};
use keycloak_auth::User;
use reqwest::Method;
use serde::{Deserialize, Serialize};
use time::OffsetDateTime;
use uuid::Uuid;

use crate::{
    clients::harness::{Error, Harness},
    domain::{NewThread, Thread, ThreadKind},
    state::AppState,
};

use super::domain::{DeepResearch, Message, Preferences};

#[derive(Serialize, Deserialize)]
struct ThreadsQuery {
    kind: Option<ThreadKind>,
    subject: Option<String>,
    limit: Option<u32>,
    offset: Option<u32>,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct MessagesQuery {
    #[serde(default, with = "time::serde::rfc3339::option")]
    before: Option<OffsetDateTime>,
    limit: Option<u32>,
}

async fn threads(
    State(harness): State<Arc<Harness>>,
    user: User,
    query: Result<Query<ThreadsQuery>, QueryRejection>,
) -> Result<Json<Vec<Thread>>, Error> {
    let Query(query) = query?;

    Ok(Json(harness.get(&user, "threads", &query).await?))
}

async fn open_thread(
    State(harness): State<Arc<Harness>>,
    user: User,
    thread: Result<Json<NewThread>, JsonRejection>,
) -> Result<Json<Thread>, Error> {
    let Json(thread) = thread?;

    let request = harness.request(Method::POST, "threads").json(&thread);

    Ok(Json(harness.send(&user, request).await?))
}

async fn messages(
    State(harness): State<Arc<Harness>>,
    user: User,
    path: Result<Path<String>, PathRejection>,
    query: Result<Query<MessagesQuery>, QueryRejection>,
) -> Result<Json<Vec<Message>>, Error> {
    let Path(thread_id) = path?;
    let Query(query) = query?;
    let thread_id = Uuid::parse_str(&thread_id).map_err(|_| Error::NotFound)?;

    Ok(Json(
        harness
            .get(&user, &format!("threads/{thread_id}/messages"), &query)
            .await?,
    ))
}

async fn deep_research(
    State(harness): State<Arc<Harness>>,
    user: User,
) -> Result<Json<Vec<DeepResearch>>, Error> {
    Ok(Json(
        harness
            .get(&user, "deep-research", &())
            .await
            .map_err(Error::loading_research)?,
    ))
}

async fn preferences(
    State(harness): State<Arc<Harness>>,
    user: User,
) -> Result<Json<Preferences>, Error> {
    let request = harness.request(Method::GET, "preferences");

    Ok(Json(
        harness
            .send(&user, request)
            .await
            .map_err(Error::loading_settings)?,
    ))
}

async fn set_preferences(
    State(harness): State<Arc<Harness>>,
    user: User,
    preferences: Result<Json<Preferences>, JsonRejection>,
) -> Result<Json<Preferences>, Error> {
    let Json(preferences) = preferences?;

    let request = harness
        .request(Method::PUT, "preferences")
        .json(&preferences);

    Ok(Json(
        harness
            .send(&user, request)
            .await
            .map_err(Error::applying_settings)?,
    ))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/preferences", get(preferences).put(set_preferences))
        .route("/api/threads", get(threads).post(open_thread))
        .route("/api/threads/{thread_id}/messages", get(messages))
        .route("/api/deep-research", get(deep_research))
}
