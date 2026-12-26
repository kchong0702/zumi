use std::collections::BTreeMap;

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
use time::OffsetDateTime;
use tokio_util::sync::CancellationToken;
use uuid::Uuid;

use crate::{
    history::{Error, History, MessagesQuery},
    state::AppState,
};

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct ExperimentsQuery {
    thread_id: Uuid,
}

#[derive(Serialize, Deserialize)]
enum Operator {
    #[serde(rename = ">")]
    Above,
    #[serde(rename = ">=")]
    AtLeast,
    #[serde(rename = "<")]
    Below,
    #[serde(rename = "<=")]
    AtMost,
}

#[derive(Serialize, Deserialize)]
struct Prediction {
    metric: String,
    operator: Operator,
    threshold: String,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Verdict {
    Supported,
    Refuted,
    Failed,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Experiment {
    run_id: String,
    name: String,
    claim: String,
    prediction: Prediction,
    run: Option<String>,
    verdict: Option<Verdict>,
    result: BTreeMap<String, String>,
    duration_ms: Option<u64>,
    code_path: Option<String>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Author {
    Agent,
    User,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct ExperimentRun {
    run: String,
    claim: String,
    verdict: Verdict,
    result: BTreeMap<String, String>,
    started_by: Author,
    #[serde(with = "time::serde::rfc3339")]
    started_at: OffsetDateTime,
    duration_ms: u64,
    exit_code: i32,
    changed_files: Vec<String>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct ExperimentDetails {
    runs: Vec<ExperimentRun>,
    script_path: String,
    output: String,
    edited: bool,
    edited_files: Vec<String>,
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
    State(history): State<History>,
    user: User,
    query: Result<Query<ExperimentsQuery>, QueryRejection>,
    page: Result<Query<MessagesQuery>, QueryRejection>,
) -> Result<Json<Vec<Experiment>>, Error> {
    let Query(query) = query?;
    let Query(page) = page?;

    let request = history
        .request(Method::GET, "experiments")
        .query(&[("thread_id", query.thread_id)])
        .query(&page);

    Ok(Json(
        history
            .send(&user, request)
            .await
            .map_err(Error::loading_experiments)?,
    ))
}

fn experiment_request(
    history: &History,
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

    Ok(history
        .request(method, &format!("experiments/{name}{action}"))
        .timeout(history.answer_timeout()))
}

async fn experiment(
    State(history): State<History>,
    user: User,
    name: Result<Path<String>, PathRejection>,
) -> Result<Json<ExperimentDetails>, Error> {
    let request = experiment_request(&history, Method::GET, name, "")?;

    Ok(Json(
        history
            .send(&user, request)
            .await
            .map_err(Error::loading_experiments)?,
    ))
}

async fn run_experiment(
    State(history): State<History>,
    State(stopping): State<CancellationToken>,
    user: User,
    name: Result<Path<String>, PathRejection>,
) -> Result<Response, Error> {
    let request =
        experiment_request(&history, Method::POST, name, "/runs")?.timeout(history.run_timeout());

    let events = history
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
    State(history): State<History>,
    user: User,
    name: Result<Path<String>, PathRejection>,
    added: Result<Json<AddToNote>, JsonRejection>,
) -> Result<Json<ExperimentDetails>, Error> {
    let Json(added) = added?;
    let request = experiment_request(&history, Method::POST, name, "/note")?.json(&added);

    Ok(Json(
        history
            .send(&user, request)
            .await
            .map_err(Error::changing_note)?,
    ))
}

async fn undo_add_to_note(
    State(history): State<History>,
    user: User,
    name: Result<Path<String>, PathRejection>,
    query: Result<Query<UndoQuery>, QueryRejection>,
) -> Result<Json<ExperimentDetails>, Error> {
    let Query(query) = query?;
    let request = experiment_request(&history, Method::DELETE, name, "/note")?.query(&query);

    Ok(Json(
        history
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
