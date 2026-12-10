use std::{
    collections::{BTreeMap, HashMap},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    time::{SystemTime, UNIX_EPOCH},
};

use axum::{
    Form, Json, Router,
    extract::{Path, RawQuery, State},
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use jsonwebtoken::{Algorithm, DecodingKey, EncodingKey, Header, Validation, decode, encode};
use serde_json::{Value, json};
use tokio::net::TcpListener;
use uuid::Uuid;

const TEST_KEY: &[u8] =
    include_bytes!("../../../../crates/keycloak-auth/tests/fixtures/test-key.pem");
const TEST_JWK: &str =
    include_str!("../../../../crates/keycloak-auth/tests/fixtures/test-jwk.json");

pub const CLIENT_SECRET: &str = "api-secret";

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs()
}

pub fn claims(token: &str) -> Value {
    let mut validation = Validation::new(Algorithm::RS256);
    validation.insecure_disable_signature_validation();
    validation.validate_aud = false;
    decode::<Value>(token, &DecodingKey::from_secret(&[]), &validation)
        .unwrap()
        .claims
}

pub struct FakeKeycloak {
    pub url: String,
    pub refusing: AtomicBool,
    issued: Mutex<HashMap<String, Uuid>>,
}

async fn discovery(State(fake): State<Arc<FakeKeycloak>>) -> Json<Value> {
    let endpoints = format!("{}/realms/zumi/protocol/openid-connect", fake.url);
    Json(json!({
        "issuer": format!("{}/realms/zumi", fake.url),
        "authorization_endpoint": format!("{endpoints}/auth"),
        "token_endpoint": format!("{endpoints}/token"),
        "jwks_uri": format!("{endpoints}/certs"),
        "response_types_supported": ["code"],
        "subject_types_supported": ["public"],
        "id_token_signing_alg_values_supported": ["RS256"],
    }))
}

async fn certs() -> Json<Value> {
    let jwk: Value = serde_json::from_str(TEST_JWK).unwrap();
    Json(json!({ "keys": [jwk] }))
}

async fn exchange(
    State(fake): State<Arc<FakeKeycloak>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> (StatusCode, Json<Value>) {
    let user = fake
        .issued
        .lock()
        .unwrap()
        .get(&form["subject_token"])
        .copied();
    match user {
        Some(user)
            if form["client_secret"] == CLIENT_SECRET && !fake.refusing.load(Ordering::SeqCst) =>
        {
            let token = fake.sign(&json!({
                "aud": form["audience"],
                "sub": user,
                "azp": form["client_id"],
            }));
            (
                StatusCode::OK,
                Json(json!({ "access_token": token, "token_type": "Bearer" })),
            )
        }
        Some(_) => (
            StatusCode::BAD_REQUEST,
            Json(json!({
                "error": "invalid_request",
                "error_description": "Requested audience not available: zumi-harness",
            })),
        ),
        None => (
            StatusCode::BAD_REQUEST,
            Json(json!({ "error": "invalid_request", "error_description": "Invalid token" })),
        ),
    }
}

impl FakeKeycloak {
    pub async fn start() -> Arc<Self> {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let fake = Arc::new(Self {
            url: format!("http://{}", listener.local_addr().unwrap()),
            refusing: AtomicBool::new(false),
            issued: Mutex::default(),
        });
        let router = Router::new()
            .route(
                "/realms/zumi/.well-known/openid-configuration",
                get(discovery),
            )
            .route("/realms/zumi/protocol/openid-connect/certs", get(certs))
            .route("/realms/zumi/protocol/openid-connect/token", post(exchange))
            .with_state(Arc::clone(&fake));
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        fake
    }

    fn sign(&self, claims: &Value) -> String {
        let mut full = json!({
            "iss": format!("{}/realms/zumi", self.url),
            "typ": "Bearer",
            "jti": Uuid::new_v4(),
            "iat": now(),
            "exp": now() + 300,
        });
        full.as_object_mut()
            .unwrap()
            .extend(claims.as_object().unwrap().clone());
        let mut header = Header::new(Algorithm::RS256);
        header.kid = Some("test-key".into());
        encode(
            &header,
            &full,
            &EncodingKey::from_rsa_pem(TEST_KEY).unwrap(),
        )
        .unwrap()
    }

    pub fn sign_out(&self, user: Uuid) {
        self.issued
            .lock()
            .unwrap()
            .retain(|_, owner| *owner != user);
    }

    pub fn app_token(&self, user: Uuid, edit: impl FnOnce(&mut Value)) -> String {
        let mut claims = json!({
            "aud": ["zumi-channel", "zumi-api"],
            "sub": user,
            "azp": "zumi-app",
        });
        edit(&mut claims);
        let token = self.sign(&claims);
        self.issued.lock().unwrap().insert(token.clone(), user);
        token
    }
}

#[derive(Debug, Clone)]
pub struct Request {
    pub path: String,
    pub query: Option<String>,
    pub claims: Value,
}

pub struct FakeHarness {
    pub url: String,
    threads: Vec<(Uuid, Value)>,
    messages: Vec<Value>,
    pub answer: Mutex<Option<(StatusCode, &'static str)>>,
    requests: Mutex<Vec<Request>>,
}

impl FakeHarness {
    fn record(&self, path: String, query: Option<String>, headers: &HeaderMap) -> Option<Uuid> {
        let token = headers["authorization"]
            .to_str()
            .unwrap()
            .strip_prefix("Bearer ")
            .unwrap();
        let claims = claims(token);
        let user = claims["sub"].as_str().and_then(|sub| sub.parse().ok());
        self.requests.lock().unwrap().push(Request {
            path,
            query,
            claims,
        });
        user
    }

    fn scripted(&self) -> Option<Response> {
        let answer = *self.answer.lock().unwrap();
        answer.map(|(status, body)| (status, body).into_response())
    }

    pub fn requests(&self) -> Vec<Request> {
        self.requests.lock().unwrap().clone()
    }
}

async fn thread_list(
    State(harness): State<Arc<FakeHarness>>,
    Path(agent): Path<String>,
    RawQuery(query): RawQuery,
    headers: HeaderMap,
) -> Response {
    let user = harness.record(format!("/{agent}/threads"), query, &headers);
    if let Some(answer) = harness.scripted() {
        return answer;
    }
    let mine: Vec<&Value> = harness
        .threads
        .iter()
        .filter(|(owner, _)| Some(*owner) == user)
        .map(|(_, thread)| thread)
        .collect();
    Json(mine).into_response()
}

async fn thread_messages(
    State(harness): State<Arc<FakeHarness>>,
    Path((agent, thread_id)): Path<(String, String)>,
    RawQuery(query): RawQuery,
    headers: HeaderMap,
) -> Response {
    let user = harness.record(
        format!("/{agent}/threads/{thread_id}/messages"),
        query,
        &headers,
    );
    if let Some(answer) = harness.scripted() {
        return answer;
    }
    let owned = harness
        .threads
        .iter()
        .any(|(owner, thread)| Some(*owner) == user && thread["id"] == thread_id);
    if owned {
        Json(&harness.messages).into_response()
    } else {
        (
            StatusCode::NOT_FOUND,
            Json(json!({ "detail": format!("No thread {thread_id}") })),
        )
            .into_response()
    }
}

impl FakeHarness {
    pub async fn start(threads: Vec<(Uuid, Value)>, messages: Vec<Value>) -> Arc<Self> {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let harness = Arc::new(Self {
            url: format!("http://{}", listener.local_addr().unwrap()),
            threads,
            messages,
            answer: Mutex::default(),
            requests: Mutex::default(),
        });
        let router = Router::new()
            .route("/{agent}/threads", get(thread_list))
            .route(
                "/{agent}/threads/{thread_id}/messages",
                get(thread_messages),
            )
            .with_state(Arc::clone(&harness));
        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });
        harness
    }
}
