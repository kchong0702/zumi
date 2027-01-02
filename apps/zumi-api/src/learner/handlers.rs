use std::sync::Arc;

use axum::{
    Json, Router,
    extract::{
        Path, State,
        rejection::{JsonRejection, PathRejection},
    },
    routing::{get, post},
};
use keycloak_auth::User;
use reqwest::Method;
use uuid::Uuid;

use crate::{
    clients::harness::{Error, Harness},
    state::AppState,
};

use super::domain::{Answer, Mark, Topic};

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

async fn answer_quiz(
    State(harness): State<Arc<Harness>>,
    user: User,
    quiz: Result<Path<Uuid>, PathRejection>,
    answers: Result<Json<Vec<Answer>>, JsonRejection>,
) -> Result<Json<Vec<Mark>>, Error> {
    let Path(quiz) = quiz?;
    let Json(answers) = answers?;

    let request = harness
        .request(Method::POST, &format!("learner/quizzes/{quiz}/answers"))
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
        .route("/api/quizzes/{quiz_id}/answers", post(answer_quiz))
}
