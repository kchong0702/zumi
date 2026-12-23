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
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::{
    history::{Error, History},
    state::AppState,
};

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Level {
    New,
    Claimed,
    Known,
    Fading,
}

#[derive(Serialize, Deserialize)]
struct Topic {
    topic: String,
    level: Level,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Given {
    Choice(u32),
    Text(String),
}

#[derive(Serialize, Deserialize)]
struct Answer {
    question: u32,
    #[serde(flatten)]
    given: Given,
}

#[derive(Serialize, Deserialize)]
struct Mark {
    question: u32,
    right: bool,
    reason: String,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct QuizzesQuery {
    thread_id: Uuid,
}

#[derive(Serialize, Deserialize)]
struct MarkedAnswer {
    choice: Option<u32>,
    text: Option<String>,
    right: bool,
    reason: String,
}

#[derive(Serialize, Deserialize)]
struct QuizQuestion {
    question: String,
    options: Vec<String>,
    answer: Option<MarkedAnswer>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Quiz {
    id: Uuid,
    run_id: String,
    topic: String,
    check: bool,
    questions: Vec<QuizQuestion>,
    level: Option<Level>,
}

async fn topics(State(history): State<History>, user: User) -> Result<Json<Vec<Topic>>, Error> {
    let request = history.request(Method::GET, "learner/topics");

    Ok(Json(
        history
            .send(&user, request)
            .await
            .map_err(Error::loading_topics)?,
    ))
}

async fn quizzes(
    State(history): State<History>,
    user: User,
    query: Result<Query<QuizzesQuery>, QueryRejection>,
) -> Result<Json<Vec<Quiz>>, Error> {
    let Query(query) = query?;

    let request = history
        .request(Method::GET, "learner/quizzes")
        .query(&[("thread_id", query.thread_id)]);

    Ok(Json(
        history
            .send(&user, request)
            .await
            .map_err(Error::loading_quizzes)?,
    ))
}

async fn answer_quiz(
    State(history): State<History>,
    user: User,
    quiz: Result<Path<Uuid>, PathRejection>,
    answers: Result<Json<Vec<Answer>>, JsonRejection>,
) -> Result<Json<Vec<Mark>>, Error> {
    let Path(quiz) = quiz?;
    let Json(answers) = answers?;

    let request = history
        .request(Method::POST, &format!("learner/quizzes/{quiz}/answers"))
        .timeout(history.answer_timeout())
        .json(&answers);

    Ok(Json(
        history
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
