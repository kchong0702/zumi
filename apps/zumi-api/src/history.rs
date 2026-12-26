mod error;

use std::{sync::Arc, time::Duration};

use axum::{
    Json, Router,
    extract::{
        Path, Query, State,
        rejection::{JsonRejection, PathRejection, QueryRejection},
    },
    http::{StatusCode, header::RETRY_AFTER},
    routing::get,
};
use keycloak_auth::{Keycloak, User};
use reqwest::Method;
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use serde_json::{Value, json};
use telemetry::trace_headers;
use time::OffsetDateTime;
use uuid::Uuid;

use crate::{config, state::AppState};

pub(crate) use error::Error;

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum ThreadKind {
    General,
    Note,
    Research,
    Background,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Thread {
    id: Uuid,
    kind: ThreadKind,
    subject: Option<String>,
    #[serde(with = "time::serde::rfc3339")]
    created_at: OffsetDateTime,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct NewThread {
    pub(crate) kind: ThreadKind,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub(crate) subject: Option<String>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Role {
    User,
    Assistant,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Message {
    id: Uuid,
    run_id: String,
    role: Role,
    content: String,
    scheduled: bool,
    #[serde(with = "time::serde::rfc3339")]
    created_at: OffsetDateTime,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum StepStatus {
    Open,
    Answered,
    NotFound,
}

#[derive(Serialize, Deserialize)]
struct ResearchStep {
    question: String,
    status: StepStatus,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum ResearchStatus {
    AwaitingApproval,
    Registering,
    Pending,
    Running,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct DeepResearch {
    thread_id: Uuid,
    run_id: Uuid,
    status: ResearchStatus,
    question: String,
    elapsed_s: f64,
    steps: Option<Vec<ResearchStep>>,
    round: Option<u32>,
    max_rounds: Option<u32>,
    note: Option<String>,
    interrupt_id: Option<String>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
enum FollowUp {
    Queue,
    Steer,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum ApprovalMode {
    Ask,
    Auto,
    AlwaysApprove,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
struct Preferences {
    #[serde(skip_serializing_if = "Option::is_none")]
    follow_up: Option<FollowUp>,
    #[serde(skip_serializing_if = "Option::is_none")]
    approvals: Option<ApprovalMode>,
}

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

struct Harness {
    http: reqwest::Client,
    url: String,
    audience: String,
    answer_timeout: Duration,
    run_timeout: Duration,
}

#[derive(Clone)]
pub(crate) struct History {
    keycloak: Arc<Keycloak>,
    harness: Arc<Harness>,
}

impl History {
    pub(crate) fn new(
        keycloak: Arc<Keycloak>,
        http: reqwest::Client,
        config: config::HarnessServer,
    ) -> Self {
        Self {
            keycloak,
            harness: Arc::new(Harness {
                http,
                url: config.url.as_str().trim_end_matches('/').to_owned(),
                audience: config.audience,
                answer_timeout: config.answer_timeout,
                run_timeout: config.run_timeout,
            }),
        }
    }

    pub(crate) fn request(&self, method: Method, path: &str) -> reqwest::RequestBuilder {
        let harness = &self.harness;

        harness
            .http
            .request(method, format!("{}/{path}", harness.url))
    }

    pub(crate) fn answer_timeout(&self) -> Duration {
        self.harness.answer_timeout
    }

    pub(crate) fn run_timeout(&self) -> Duration {
        self.harness.run_timeout
    }

    pub(crate) async fn response(
        &self,
        user: &User,
        request: reqwest::RequestBuilder,
    ) -> Result<reqwest::Response, Error> {
        let token = self.keycloak.exchange(user, &self.harness.audience).await?;

        let response = request
            .bearer_auth(token.as_str())
            .headers(trace_headers())
            .send()
            .await?;

        match response.status() {
            status if status.is_success() => Ok(response),
            StatusCode::NOT_FOUND => Err(Error::NotFound),
            StatusCode::UNPROCESSABLE_ENTITY => Err(Error::Invalid),
            StatusCode::TOO_MANY_REQUESTS => {
                Err(Error::Busy(response.headers().get(RETRY_AFTER).cloned()))
            }
            status => Err(Error::Refused(status)),
        }
    }

    pub(crate) async fn send<T: DeserializeOwned>(
        &self,
        user: &User,
        request: reqwest::RequestBuilder,
    ) -> Result<T, Error> {
        Ok(self.response(user, request).await?.json().await?)
    }

    async fn get<T: DeserializeOwned>(
        &self,
        user: &User,
        path: &str,
        query: &impl Serialize,
    ) -> Result<T, Error> {
        let request = self.request(Method::GET, path).query(query);

        self.send(user, request).await
    }

    pub(crate) async fn start_run(
        &self,
        user: &User,
        thread: &NewThread,
        run_id: Uuid,
        message: &str,
        forwarded_props: Value,
    ) -> Result<(), Error> {
        let request = self.request(Method::POST, "threads").json(thread);
        let thread: Thread = self.send(user, request).await?;

        let request = self.request(Method::POST, "runs").json(&json!({
            "threadId": thread.id,
            "runId": run_id,
            "messages": [{ "id": run_id, "role": "user", "content": message }],
            "state": {},
            "tools": [],
            "context": [],
            "forwardedProps": forwarded_props,
        }));

        self.response(user, request).await?;

        Ok(())
    }
}

async fn threads(
    State(history): State<History>,
    user: User,
    query: Result<Query<ThreadsQuery>, QueryRejection>,
) -> Result<Json<Vec<Thread>>, Error> {
    let Query(query) = query?;

    Ok(Json(history.get(&user, "threads", &query).await?))
}

async fn open_thread(
    State(history): State<History>,
    user: User,
    thread: Result<Json<NewThread>, JsonRejection>,
) -> Result<Json<Thread>, Error> {
    let Json(thread) = thread?;

    let request = history.request(Method::POST, "threads").json(&thread);

    Ok(Json(history.send(&user, request).await?))
}

async fn messages(
    State(history): State<History>,
    user: User,
    path: Result<Path<String>, PathRejection>,
    query: Result<Query<MessagesQuery>, QueryRejection>,
) -> Result<Json<Vec<Message>>, Error> {
    let Path(thread_id) = path?;
    let Query(query) = query?;
    let thread_id = Uuid::parse_str(&thread_id).map_err(|_| Error::NotFound)?;

    Ok(Json(
        history
            .get(&user, &format!("threads/{thread_id}/messages"), &query)
            .await?,
    ))
}

async fn deep_research(
    State(history): State<History>,
    user: User,
) -> Result<Json<Vec<DeepResearch>>, Error> {
    Ok(Json(
        history
            .get(&user, "deep-research", &())
            .await
            .map_err(Error::loading_research)?,
    ))
}

async fn preferences(
    State(history): State<History>,
    user: User,
) -> Result<Json<Preferences>, Error> {
    let request = history.request(Method::GET, "preferences");

    Ok(Json(
        history
            .send(&user, request)
            .await
            .map_err(Error::loading_settings)?,
    ))
}

async fn set_preferences(
    State(history): State<History>,
    user: User,
    preferences: Result<Json<Preferences>, JsonRejection>,
) -> Result<Json<Preferences>, Error> {
    let Json(preferences) = preferences?;

    let request = history
        .request(Method::PUT, "preferences")
        .json(&preferences);

    Ok(Json(
        history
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
