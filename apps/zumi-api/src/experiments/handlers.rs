use std::sync::Arc;

use axum::{
    Json, Router,
    body::Body,
    extract::{
        Path, Query, State,
        rejection::{JsonRejection, PathRejection, QueryRejection},
    },
    http::header::CONTENT_TYPE,
    response::{IntoResponse, Response},
    routing::{get, post},
};
use futures_util::StreamExt;
use keycloak_auth::User;
use reqwest::{Method, RequestBuilder};
use serde::{Deserialize, Serialize};
use tokio_util::sync::CancellationToken;
use uuid::Uuid;

use crate::{
    clients::harness::{Error, Harness},
    history::MessagesQuery,
    preferences::Preferences,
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

fn experiment_request(
    harness: &Harness,
    method: Method,
    name: Result<Path<String>, PathRejection>,
    action: &str,
) -> Result<RequestBuilder, Error> {
    let Path(name) = name?;

    if !name
        .bytes()
        .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || byte == b'-')
    {
        return Err(Error::NotFound);
    }

    Ok(harness
        .request(method, &format!("experiments/{name}{action}"))
        .timeout(harness.answer_timeout()))
}

async fn experiment(
    State(harness): State<Arc<Harness>>,
    user: User,
    name: Result<Path<String>, PathRejection>,
) -> Result<Json<ExperimentDetails>, Error> {
    let request = experiment_request(&harness, Method::GET, name, "")?;

    Ok(Json(
        harness
            .send(&user, request)
            .await
            .map_err(Error::loading_experiments)?,
    ))
}

async fn run_experiment(
    State(harness): State<Arc<Harness>>,
    State(preferences): State<Preferences>,
    State(stopping): State<CancellationToken>,
    user: User,
    name: Result<Path<String>, PathRejection>,
) -> Result<Response, Error> {
    let request = experiment_request(&harness, Method::POST, name, "/runs")?;

    let settings = preferences
        .settings(user.id)
        .await
        .map_err(|error| Error::from(error).running_experiment())?;

    let request = request
        .query(&[("dailyLimit", settings.daily_limit)])
        .timeout(harness.run_timeout());

    let events = harness
        .response(&user, request)
        .await
        .map_err(Error::running_experiment)?
        .bytes_stream()
        .take_until(stopping.cancelled_owned());

    Ok((
        [(CONTENT_TYPE, "text/event-stream")],
        Body::from_stream(events),
    )
        .into_response())
}

async fn add_to_note(
    State(harness): State<Arc<Harness>>,
    user: User,
    name: Result<Path<String>, PathRejection>,
    added: Result<Json<AddToNote>, JsonRejection>,
) -> Result<Json<ExperimentDetails>, Error> {
    let Json(added) = added?;
    let request = experiment_request(&harness, Method::POST, name, "/note")?.json(&added);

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
    let request = experiment_request(&harness, Method::DELETE, name, "/note")?.query(&query);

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
        .route("/api/experiments/{name}", get(experiment))
        .route("/api/experiments/{name}/runs", post(run_experiment))
        .route(
            "/api/experiments/{name}/note",
            post(add_to_note).delete(undo_add_to_note),
        )
}
