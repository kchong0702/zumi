use std::sync::Arc;

use axum::{
    Json, Router,
    extract::{
        Path, Query, State,
        rejection::{JsonRejection, PathRejection, QueryRejection},
    },
    routing::{get, post},
};
use keycloak_auth::User;
use reqwest::{Method, RequestBuilder};
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::{
    clients::harness::{Error, Harness},
    history::MessagesQuery,
    state::AppState,
};

use super::domain::{Experiment, ExperimentDetails};

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct ExperimentsQuery {
    thread_id: Uuid,
}

#[derive(Serialize, Deserialize)]
struct AddToNote {
    run: String,
    note: String,
}

#[derive(Serialize, Deserialize)]
struct UndoQuery {
    run: String,
    note: String,
}

async fn experiments(
    State(harness): State<Arc<Harness>>,
    user: User,
    query: Result<Query<ExperimentsQuery>, QueryRejection>,
    page: Result<Query<MessagesQuery>, QueryRejection>,
) -> Result<Json<Vec<Experiment>>, Error> {
    let Query(query) = query?;
    let Query(page) = page?;

    let request = harness
        .request(Method::GET, "experiments")
        .query(&[("thread_id", query.thread_id)])
        .query(&page);

    Ok(Json(
        harness
            .send(&user, request)
            .await
            .map_err(Error::loading_experiments)?,
    ))
}

fn note_request(
    harness: &Harness,
    method: Method,
    name: Result<Path<String>, PathRejection>,
) -> Result<RequestBuilder, Error> {
    let Path(name) = name?;

    if !name
        .bytes()
        .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-')
    {
        return Err(Error::NotFound);
    }

    Ok(harness
        .request(method, &format!("experiments/{name}/note"))
        .timeout(harness.answer_timeout()))
}

async fn add_to_note(
    State(harness): State<Arc<Harness>>,
    user: User,
    name: Result<Path<String>, PathRejection>,
    added: Result<Json<AddToNote>, JsonRejection>,
) -> Result<Json<ExperimentDetails>, Error> {
    let Json(added) = added?;
    let request = note_request(&harness, Method::POST, name)?.json(&added);

    Ok(Json(
        harness
            .send(&user, request)
            .await
            .map_err(Error::changing_note)?,
    ))
}

async fn undo_add_to_note(
    State(harness): State<Arc<Harness>>,
    user: User,
    name: Result<Path<String>, PathRejection>,
    query: Result<Query<UndoQuery>, QueryRejection>,
) -> Result<Json<ExperimentDetails>, Error> {
    let Query(query) = query?;
    let request = note_request(&harness, Method::DELETE, name)?.query(&query);

    Ok(Json(
        harness
            .send(&user, request)
            .await
            .map_err(Error::changing_note)?,
    ))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/experiments", get(experiments))
        .route(
            "/api/experiments/{name}/note",
            post(add_to_note).delete(undo_add_to_note),
        )
}
