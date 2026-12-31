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
use reqwest::Method;
use serde::Deserialize;
use uuid::Uuid;

use crate::{
    clients::harness::{Error, Harness},
    preferences::Preferences,
    state::AppState,
};

use super::domain::{Answer, Mark, Quiz, Topic};

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct QuizzesQuery {
    thread_id: Uuid,
}

async fn topics(
    State(harness): State<Arc<Harness>>,
    user: User,
) -> Result<Json<Vec<Topic>>, Error> {
    let request = harness.request(Method::GET, "learner/topics");

    Ok(Json(
        harness
            .send(&user, request)
            .await
            .map_err(Error::loading_topics)?,
    ))
}

async fn quizzes(
    State(harness): State<Arc<Harness>>,
    user: User,
    query: Result<Query<QuizzesQuery>, QueryRejection>,
) -> Result<Json<Vec<Quiz>>, Error> {
    let Query(query) = query?;

    let request = harness
        .request(Method::GET, "learner/quizzes")
        .query(&[("thread_id", query.thread_id)]);

    Ok(Json(
        harness
            .send(&user, request)
            .await
            .map_err(Error::loading_quizzes)?,
    ))
}

async fn answer_quiz(
    State(harness): State<Arc<Harness>>,
    State(preferences): State<Preferences>,
    user: User,
    quiz: Result<Path<Uuid>, PathRejection>,
    answers: Result<Json<Vec<Answer>>, JsonRejection>,
) -> Result<Json<Vec<Mark>>, Error> {
    let Path(quiz) = quiz?;
    let Json(answers) = answers?;

    let settings = preferences
        .settings(user.id)
        .await
        .map_err(|error| Error::from(error).recording_answers())?;

    let request = harness
        .request(Method::POST, &format!("learner/quizzes/{quiz}/answers"))
        .query(&[("dailyLimit", settings.daily_limit)])
        .timeout(harness.answer_timeout())
        .json(&answers);

    Ok(Json(
        harness
            .send(&user, request)
            .await
            .map_err(Error::recording_answers)?,
    ))
}

pub(crate) fn router() -> Router<AppState> {
    Router::new()
        .route("/api/topics", get(topics))
        .route("/api/quizzes", get(quizzes))
        .route("/api/quizzes/{quiz_id}/answers", post(answer_quiz))
}
