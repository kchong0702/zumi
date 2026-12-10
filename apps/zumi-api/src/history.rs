mod error;

use std::sync::Arc;

use axum::{
    Json, Router,
    extract::{
        FromRef, Path, Query, State,
        rejection::{PathRejection, QueryRejection},
    },
    http::StatusCode,
    routing::get,
};
use keycloak_auth::{Keycloak, User};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use time::OffsetDateTime;
use uuid::Uuid;

use crate::config;

use error::Error;

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum ThreadKind {
    General,
    Subject,
    DeepResearch,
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
    #[serde(with = "time::serde::rfc3339")]
    created_at: OffsetDateTime,
}

#[derive(Serialize, Deserialize)]
struct ThreadsQuery {
    kind: Option<ThreadKind>,
    subject: Option<String>,
    limit: Option<u32>,
    offset: Option<u32>,
}

#[derive(Serialize, Deserialize)]
struct MessagesQuery {
    #[serde(default, with = "time::serde::rfc3339::option")]
    before: Option<OffsetDateTime>,
    limit: Option<u32>,
}

struct Harness {
    http: reqwest::Client,
    url: String,
    audience: String,
    agents: Vec<String>,
}

#[derive(Clone)]
pub(crate) struct History {
    keycloak: Arc<Keycloak>,
    harness: Arc<Harness>,
}

impl FromRef<History> for Arc<Keycloak> {
    fn from_ref(history: &History) -> Self {
        Arc::clone(&history.keycloak)
    }
}

impl History {
    pub(crate) fn new(
        keycloak: Arc<Keycloak>,
        http: reqwest::Client,
        config: config::Harness,
    ) -> Self {
        Self {
            keycloak,
            harness: Arc::new(Harness {
                http,
                url: config.url.trim_end_matches('/').to_owned(),
                audience: config.audience,
                agents: config.agents,
            }),
        }
    }

    async fn get<T: DeserializeOwned>(
        &self,
        user: &User,
        agent: &str,
        path: &str,
        query: &impl Serialize,
    ) -> Result<T, Error> {
        let harness = &self.harness;
        if !harness.agents.iter().any(|allowed| allowed == agent) {
            return Err(Error::NotFound);
        }
        let token = self.keycloak.exchange(user, &harness.audience).await?;
        let response = harness
            .http
            .get(format!("{}/{agent}/{path}", harness.url))
            .bearer_auth(token.as_str())
            .query(query)
            .send()
            .await?;
        match response.status() {
            status if status.is_success() => Ok(response.json().await?),
            StatusCode::NOT_FOUND => Err(Error::NotFound),
            StatusCode::UNPROCESSABLE_ENTITY => Err(Error::Invalid),
            status => Err(Error::Refused(status)),
        }
    }
}

async fn threads(
    State(history): State<History>,
    user: User,
    agent: Result<Path<String>, PathRejection>,
    query: Result<Query<ThreadsQuery>, QueryRejection>,
) -> Result<Json<Vec<Thread>>, Error> {
    let Path(agent) = agent?;
    let Query(query) = query?;
    Ok(Json(history.get(&user, &agent, "threads", &query).await?))
}

async fn messages(
    State(history): State<History>,
    user: User,
    path: Result<Path<(String, String)>, PathRejection>,
    query: Result<Query<MessagesQuery>, QueryRejection>,
) -> Result<Json<Vec<Message>>, Error> {
    let Path((agent, thread_id)) = path?;
    let Query(query) = query?;
    let thread_id = Uuid::parse_str(&thread_id).map_err(|_| Error::NotFound)?;
    Ok(Json(
        history
            .get(
                &user,
                &agent,
                &format!("threads/{thread_id}/messages"),
                &query,
            )
            .await?,
    ))
}

pub(crate) fn router(history: History) -> Router {
    Router::new()
        .route("/api/{agent}/threads", get(threads))
        .route("/api/{agent}/threads/{thread_id}/messages", get(messages))
        .with_state(history)
}
