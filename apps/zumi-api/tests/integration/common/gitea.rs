use std::{
    collections::{HashMap, HashSet},
    sync::{Arc, Mutex},
    time::Duration,
};

use axum::{
    Json, Router,
    extract::{Path, Query, Request, State},
    http::{StatusCode, header::AUTHORIZATION},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{delete, get, post},
};
use base64::{Engine, prelude::BASE64_STANDARD};
use serde_json::{Value, json};
use time::{OffsetDateTime, format_description::well_known::Rfc3339};
use tokio::net::TcpListener;
use uuid::Uuid;

use super::{GITEA_ADMIN, GITEA_PASSWORD};

struct Token {
    owner: String,
    asked: Value,
    created_at: OffsetDateTime,
}

#[derive(Default)]
struct Kept {
    repos: HashMap<String, Value>,
    users: HashMap<String, Value>,
    collaborators: HashSet<(String, String)>,
    tokens: HashMap<String, Token>,
}

#[derive(Default)]
pub struct FakeGitea {
    pub url: String,
    pub creations_until_outage: Mutex<Option<usize>>,
    pub undeletable: Mutex<Option<String>>,
    kept: Mutex<Kept>,
}

async fn admin_only(request: Request, next: Next) -> Response {
    let admin = format!(
        "Basic {}",
        BASE64_STANDARD.encode(format!("{GITEA_ADMIN}:{GITEA_PASSWORD}"))
    );

    if request.headers()[AUTHORIZATION] == admin {
        next.run(request).await
    } else {
        StatusCode::UNAUTHORIZED.into_response()
    }
}

async fn create_repo(State(gitea): State<Arc<FakeGitea>>, Json(repo): Json<Value>) -> StatusCode {
    if gitea.is_down() {
        return StatusCode::SERVICE_UNAVAILABLE;
    }

    let name = repo["name"].as_str().unwrap().to_owned();

    match gitea.kept.lock().unwrap().repos.insert(name, repo) {
        None => StatusCode::CREATED,
        Some(_) => StatusCode::CONFLICT,
    }
}

async fn create_user(State(gitea): State<Arc<FakeGitea>>, Json(user): Json<Value>) -> StatusCode {
    if gitea.is_down() {
        return StatusCode::SERVICE_UNAVAILABLE;
    }

    let name = user["username"].as_str().unwrap().to_owned();

    match gitea.kept.lock().unwrap().users.insert(name, user) {
        None => StatusCode::CREATED,
        Some(_) => StatusCode::CONFLICT,
    }
}

async fn collaborates(
    State(gitea): State<Arc<FakeGitea>>,
    Path(access): Path<(String, String)>,
) -> StatusCode {
    let kept = gitea.kept.lock().unwrap();

    if kept.collaborators.contains(&access) {
        StatusCode::NO_CONTENT
    } else if kept.repos.contains_key(&access.0) && !kept.users.contains_key(&access.1) {
        StatusCode::UNPROCESSABLE_ENTITY
    } else {
        StatusCode::NOT_FOUND
    }
}

async fn add_collaborator(
    State(gitea): State<Arc<FakeGitea>>,
    Path((repo, user)): Path<(String, String)>,
) -> StatusCode {
    let mut kept = gitea.kept.lock().unwrap();

    if !kept.repos.contains_key(&repo) || !kept.users.contains_key(&user) {
        return StatusCode::NOT_FOUND;
    }

    kept.collaborators.insert((repo, user));

    StatusCode::NO_CONTENT
}

async fn create_token(
    State(gitea): State<Arc<FakeGitea>>,
    Path(user): Path<String>,
    Json(token): Json<Value>,
) -> (StatusCode, Json<Value>) {
    let secret = Uuid::new_v4().simple().to_string();
    let answer = json!({ "name": token["name"], "sha1": secret });

    gitea.kept.lock().unwrap().tokens.insert(
        secret,
        Token {
            owner: user,
            asked: token,
            created_at: OffsetDateTime::now_utc(),
        },
    );

    (StatusCode::CREATED, Json(answer))
}

fn page(items: Vec<Value>, query: &HashMap<String, String>) -> Json<Vec<Value>> {
    let page: usize = query["page"].parse().unwrap();

    Json(items.into_iter().skip(2 * (page - 1)).take(2).collect())
}

async fn list_users(
    State(gitea): State<Arc<FakeGitea>>,
    Query(query): Query<HashMap<String, String>>,
) -> Json<Vec<Value>> {
    let kept = gitea.kept.lock().unwrap();
    let mut names: Vec<&str> = kept.users.keys().map(String::as_str).collect();
    names.push(GITEA_ADMIN);
    names.sort_unstable();

    page(
        names.iter().map(|name| json!({ "login": name })).collect(),
        &query,
    )
}

async fn list_tokens(
    State(gitea): State<Arc<FakeGitea>>,
    Path(user): Path<String>,
    Query(query): Query<HashMap<String, String>>,
) -> Json<Vec<Value>> {
    let kept = gitea.kept.lock().unwrap();

    let mut tokens: Vec<&Token> = kept
        .tokens
        .values()
        .filter(|token| token.owner == user)
        .collect();

    tokens.sort_unstable_by_key(|token| token.created_at);

    page(
        tokens
            .iter()
            .map(|token| {
                json!({
                    "name": token.asked["name"],
                    "sha1": "",
                    "created_at": token.created_at.format(&Rfc3339).unwrap(),
                })
            })
            .collect(),
        &query,
    )
}

async fn delete_token(
    State(gitea): State<Arc<FakeGitea>>,
    Path((user, name)): Path<(String, String)>,
) -> StatusCode {
    if gitea.undeletable.lock().unwrap().as_ref() == Some(&user) {
        return StatusCode::INTERNAL_SERVER_ERROR;
    }

    let tokens = &mut gitea.kept.lock().unwrap().tokens;
    let before = tokens.len();
    tokens.retain(|_, token| token.owner != user || token.asked["name"] != name);

    if tokens.len() < before {
        StatusCode::NO_CONTENT
    } else {
        StatusCode::NOT_FOUND
    }
}

impl FakeGitea {
    pub async fn start() -> Arc<Self> {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();

        let gitea = Arc::new(Self {
            url: format!("http://{}", listener.local_addr().unwrap()),
            ..Self::default()
        });

        let router = Router::new()
            .route("/api/v1/user/repos", post(create_repo))
            .route("/api/v1/admin/users", get(list_users).post(create_user))
            .route(
                "/api/v1/repos/zumi-admin/{repo}/collaborators/{user}",
                get(collaborates).put(add_collaborator),
            )
            .route(
                "/api/v1/users/{user}/tokens",
                get(list_tokens).post(create_token),
            )
            .route("/api/v1/users/{user}/tokens/{name}", delete(delete_token))
            .layer(middleware::from_fn(admin_only))
            .with_state(Arc::clone(&gitea));

        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        gitea
    }

    fn is_down(&self) -> bool {
        let mut until = self.creations_until_outage.lock().unwrap();
        let down = *until == Some(0);
        *until = until.and_then(|left| left.checked_sub(1));

        down
    }

    pub fn repos(&self) -> Vec<Value> {
        self.kept.lock().unwrap().repos.values().cloned().collect()
    }

    pub fn user(&self, name: Uuid) -> Value {
        self.kept.lock().unwrap().users[&name.to_string()].clone()
    }

    pub fn repos_open_to(&self, token: &str) -> Vec<String> {
        let kept = self.kept.lock().unwrap();

        let Some(token) = kept.tokens.get(token) else {
            return Vec::new();
        };

        kept.collaborators
            .iter()
            .filter(|(_, user)| *user == token.owner)
            .map(|(repo, _)| repo.clone())
            .collect()
    }

    pub fn scopes(&self, token: &str) -> Value {
        self.kept.lock().unwrap().tokens[token].asked["scopes"].clone()
    }

    pub fn add_user(&self, name: &str) {
        self.kept
            .lock()
            .unwrap()
            .users
            .insert(name.to_owned(), json!({ "username": name }));
    }

    pub fn add_token(&self, owner: &str, name: &str, age: Duration) {
        self.kept.lock().unwrap().tokens.insert(
            Uuid::new_v4().to_string(),
            Token {
                owner: owner.to_owned(),
                asked: json!({ "name": name }),
                created_at: OffsetDateTime::now_utc() - age,
            },
        );
    }

    pub fn token_names(&self, owner: &str) -> Vec<String> {
        let kept = self.kept.lock().unwrap();

        let mut names: Vec<String> = kept
            .tokens
            .values()
            .filter(|token| token.owner == owner)
            .map(|token| token.asked["name"].as_str().unwrap().to_owned())
            .collect();

        names.sort_unstable();

        names
    }

    pub fn tokens(&self) -> usize {
        self.kept.lock().unwrap().tokens.len()
    }
}
