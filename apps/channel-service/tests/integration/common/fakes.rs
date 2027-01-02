use std::{
    collections::{BTreeMap, HashMap},
    convert::Infallible,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use axum::{
    Form, Json, Router,
    body::{Body, Bytes},
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri, header::CONTENT_TYPE},
    response::{IntoResponse, Response},
    routing::{delete, get, post, put},
};
use futures_util::stream;
use jsonwebtoken::{Algorithm, EncodingKey, Header, encode};
use serde_json::{Value, json};
use tokio::{net::TcpListener, sync::Notify, time::sleep};
use uuid::Uuid;

use super::THREAD;

pub const FIRST_EVENT_ID: i64 = 101;

const TEST_KEY: &[u8] =
    include_bytes!("../../../../../lib/keycloak-auth/tests/fixtures/keys/signing-key.pem");
const TEST_JWK: &str =
    include_str!("../../../../../lib/keycloak-auth/tests/fixtures/keys/signing-key.jwk.json");
const ROTATED_KEY: &[u8] = include_bytes!("../../fixtures/keys/rotated-key.pem");
const ROTATED_JWK: &str = include_str!("../../fixtures/keys/rotated-key.jwk.json");

pub const CLIENT_SECRET: &str = "channel-secret";
pub const CLIENT_TOKEN: &str = "channel-client-token";

pub struct FakeKeycloak {
    pub url: String,
    rotated: AtomicBool,
    issued: Mutex<HashMap<String, Uuid>>,
    exchanges: Mutex<Vec<BTreeMap<String, String>>>,
    client_grants: Mutex<Vec<BTreeMap<String, String>>>,
    pub refuses_client_grants: AtomicBool,
}

pub fn harness_token(user: Uuid) -> String {
    format!("harness-token-{user}")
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

async fn certs(State(fake): State<Arc<FakeKeycloak>>) -> Json<Value> {
    let jwk = if fake.rotated.load(Ordering::SeqCst) {
        ROTATED_JWK
    } else {
        TEST_JWK
    };

    let jwk: Value = serde_json::from_str(jwk).unwrap();

    Json(json!({ "keys": [jwk] }))
}

async fn token(
    State(fake): State<Arc<FakeKeycloak>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> (StatusCode, Json<Value>) {
    if form["grant_type"] == "client_credentials" {
        fake.client_grants.lock().unwrap().push(form.clone());

        return if form["client_secret"] == CLIENT_SECRET
            && !fake.refuses_client_grants.load(Ordering::SeqCst)
        {
            (
                StatusCode::OK,
                Json(
                    json!({ "access_token": CLIENT_TOKEN, "token_type": "Bearer", "expires_in": 300 }),
                ),
            )
        } else {
            (
                StatusCode::UNAUTHORIZED,
                Json(json!({ "error": "unauthorized_client" })),
            )
        };
    }

    fake.exchanges.lock().unwrap().push(form.clone());

    let user = fake
        .issued
        .lock()
        .unwrap()
        .get(&form["subject_token"])
        .copied();

    match user {
        Some(user) if form["client_secret"] == CLIENT_SECRET => (
            StatusCode::OK,
            Json(json!({ "access_token": harness_token(user), "token_type": "Bearer" })),
        ),
        _ => (
            StatusCode::BAD_REQUEST,
            Json(json!({ "error": "invalid_request" })),
        ),
    }
}

impl FakeKeycloak {
    pub async fn start() -> Arc<Self> {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();

        let fake = Arc::new(Self {
            url: format!("http://{}", listener.local_addr().unwrap()),
            rotated: AtomicBool::new(false),
            issued: Mutex::default(),
            exchanges: Mutex::default(),
            client_grants: Mutex::default(),
            refuses_client_grants: AtomicBool::new(false),
        });

        let router = Router::new()
            .route(
                "/realms/zumi/.well-known/openid-configuration",
                get(discovery),
            )
            .route("/realms/zumi/protocol/openid-connect/certs", get(certs))
            .route("/realms/zumi/protocol/openid-connect/token", post(token))
            .with_state(Arc::clone(&fake));

        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        fake
    }

    pub fn token(&self, user: Uuid, edit: impl FnOnce(&mut Value)) -> String {
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_secs();

        let mut claims = json!({
            "iss": format!("{}/realms/zumi", self.url),
            "aud": "zumi-channel",
            "sub": user,
            "azp": "zumi-app",
            "typ": "Bearer",
            "jti": Uuid::new_v4(),
            "iat": now,
            "exp": now + 300,
        });

        edit(&mut claims);

        let (kid, key) = if self.rotated.load(Ordering::SeqCst) {
            ("rotated-key", ROTATED_KEY)
        } else {
            ("test-key", TEST_KEY)
        };

        let mut header = Header::new(Algorithm::RS256);
        header.kid = Some(kid.into());
        let token = encode(&header, &claims, &EncodingKey::from_rsa_pem(key).unwrap()).unwrap();
        self.issued.lock().unwrap().insert(token.clone(), user);

        token
    }

    pub fn rotate(&self) {
        self.rotated.store(true, Ordering::SeqCst);
    }

    pub fn exchanges(&self) -> Vec<BTreeMap<String, String>> {
        self.exchanges.lock().unwrap().clone()
    }

    pub fn client_grants(&self) -> Vec<BTreeMap<String, String>> {
        self.client_grants.lock().unwrap().clone()
    }
}

#[derive(Clone)]
pub enum Chunk {
    Data(String),
    Pause(Duration),
    Hold,
}

#[derive(Default)]
pub struct Script {
    pub texts: Vec<&'static str>,
    pub cancelled: bool,
    pub post_status: Option<StatusCode>,
    pub post_detail: Option<Value>,
    pub post_sends: Option<usize>,
    pub post_then: Vec<Chunk>,
    pub others_thread: Option<Uuid>,
    pub events_failures: usize,
    pub events_replay: bool,
    pub events_answer: Option<Vec<Chunk>>,
    pub action_status: Option<StatusCode>,
}

#[derive(Debug, Clone)]
pub struct Request {
    pub method: String,
    pub path: String,
    pub authorization: String,
    pub last_event_id: Option<String>,
    pub traceparent: Option<String>,
    pub body: Option<Value>,
}

pub struct FakeHarness {
    pub url: String,
    events: Vec<String>,
    script: Mutex<Script>,
    requests: Mutex<Vec<Request>>,
    pub left: Notify,
}

struct Left(Arc<FakeHarness>);

impl Drop for Left {
    fn drop(&mut self) {
        self.0.left.notify_one();
    }
}

pub fn event(id: i64, data: &str) -> Chunk {
    Chunk::Data(format!(": ping\n\nid: {id}\ndata: {data}\n\n"))
}

pub fn event_without_id(data: &str) -> Chunk {
    Chunk::Data(format!("data: {data}\n\n"))
}

fn sse(harness: &Arc<FakeHarness>, chunks: Vec<Chunk>) -> Response {
    let harness = Arc::clone(harness);

    let chunks = stream::unfold(chunks.into_iter(), move |mut chunks| {
        let harness = Arc::clone(&harness);

        async move {
            loop {
                match chunks.next()? {
                    Chunk::Data(data) => {
                        return Some((Ok::<_, Infallible>(Bytes::from(data)), chunks));
                    }
                    Chunk::Pause(pause) => sleep(pause).await,
                    Chunk::Hold => {
                        let _left = Left(Arc::clone(&harness));
                        std::future::pending::<()>().await;
                    }
                }
            }
        }
    });

    (
        [(CONTENT_TYPE, "text/event-stream")],
        Body::from_stream(chunks),
    )
        .into_response()
}

fn record(
    harness: &FakeHarness,
    method: &str,
    path: String,
    headers: &HeaderMap,
    body: Option<Value>,
) {
    let header = |name: &str| {
        headers
            .get(name)
            .map(|value| value.to_str().unwrap().to_owned())
    };

    harness.requests.lock().unwrap().push(Request {
        method: method.into(),
        path,
        authorization: header("authorization").unwrap_or_default(),
        last_event_id: header("last-event-id"),
        traceparent: header("traceparent"),
        body,
    });
}

async fn post_run(
    State(harness): State<Arc<FakeHarness>>,
    uri: Uri,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Response {
    let thread = body["threadId"].clone();

    record(
        &harness,
        "POST",
        uri.path().to_owned(),
        &headers,
        Some(body),
    );

    if harness
        .script
        .lock()
        .unwrap()
        .others_thread
        .is_some_and(|others| thread == json!(others))
    {
        return (
            StatusCode::NOT_FOUND,
            Json(json!({ "detail": format!("No thread {thread}") })),
        )
            .into_response();
    }

    let (status, chunks) = {
        let script = harness.script.lock().unwrap();
        let sends = script.post_sends.unwrap_or(harness.events.len());
        let mut chunks = harness.events_from(0, sends);
        chunks.extend(script.post_then.iter().cloned());
        (
            script
                .post_status
                .map(|status| (status, script.post_detail.clone())),
            chunks,
        )
    };

    match status {
        Some((status, detail)) => (
            status,
            Json(json!({ "detail": detail.unwrap_or_else(|| json!({ "message": "Another run is running on this thread", "runId": null })) })),
        )
            .into_response(),
        None => sse(&harness, chunks),
    }
}

async fn run_events(
    State(harness): State<Arc<FakeHarness>>,
    uri: Uri,
    headers: HeaderMap,
) -> Response {
    record(&harness, "GET", uri.path().to_owned(), &headers, None);

    let chunks = {
        let mut script = harness.script.lock().unwrap();

        if script.events_failures > 0 {
            script.events_failures = script.events_failures.saturating_sub(1);
            return (StatusCode::SERVICE_UNAVAILABLE, "unavailable").into_response();
        }

        if let Some(chunks) = &script.events_answer {
            chunks.clone()
        } else if script.events_replay {
            harness.events_from(0, script.post_sends.unwrap_or(harness.events.len()))
        } else {
            let after: i64 = headers["last-event-id"].to_str().unwrap().parse().unwrap();
            let from = usize::try_from(after - FIRST_EVENT_ID + 1).unwrap_or(0);
            harness.events_from(from, harness.events.len())
        }
    };

    sse(&harness, chunks)
}

async fn cancel_run(
    State(harness): State<Arc<FakeHarness>>,
    uri: Uri,
    headers: HeaderMap,
) -> StatusCode {
    record(&harness, "POST", uri.path().to_owned(), &headers, None);
    let status = harness.script.lock().unwrap().action_status;

    status.unwrap_or(StatusCode::ACCEPTED)
}

async fn act_on_run(
    State(harness): State<Arc<FakeHarness>>,
    method: Method,
    uri: Uri,
    headers: HeaderMap,
    body: Option<Json<Value>>,
) -> StatusCode {
    record(
        &harness,
        method.as_str(),
        uri.path().to_owned(),
        &headers,
        body.map(|Json(body)| body),
    );

    let status = harness.script.lock().unwrap().action_status;

    status.unwrap_or(StatusCode::NO_CONTENT)
}

impl FakeHarness {
    pub async fn start(script: Script) -> Arc<Self> {
        let mut events = vec![
            json!({ "type": "RUN_STARTED", "threadId": THREAD, "metadata": { "agent": "sothoth" } })
                .to_string(),
        ];

        for text in &script.texts {
            events.push(
                json!({ "type": "TEXT_MESSAGE_CONTENT", "delta": text, "metadata": { "agent": "sothoth" } })
                    .to_string(),
            );
        }

        events.push(if script.cancelled {
            r#"{"type":"RUN_FINISHED","outcome":{"type":"cancelled"},"metadata":{"agent":"sothoth"}}"#.to_owned()
        } else {
            r#"{"type":"RUN_FINISHED","metadata":{"agent":"sothoth"}}"#.to_owned()
        });

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();

        let harness = Arc::new(Self {
            url: format!("http://{}", listener.local_addr().unwrap()),
            events,
            script: Mutex::new(script),
            requests: Mutex::default(),
            left: Notify::new(),
        });

        let router = Router::new()
            .route("/runs", post(post_run))
            .route("/runs/{run_id}/events", get(run_events))
            .route("/runs/{run_id}/cancel", post(cancel_run))
            .route("/runs/{run_id}", delete(act_on_run))
            .route("/runs/{run_id}/message", put(act_on_run))
            .route("/runs/{run_id}/send-now", post(act_on_run))
            .with_state(Arc::clone(&harness));

        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        harness
    }

    fn events_from(&self, from: usize, to: usize) -> Vec<Chunk> {
        (from..to)
            .map(|index| {
                event(
                    FIRST_EVENT_ID + i64::try_from(index).unwrap(),
                    &self.events[index],
                )
            })
            .collect()
    }

    pub fn requests(&self, method: &str, path: &str) -> Vec<Request> {
        self.requests
            .lock()
            .unwrap()
            .iter()
            .filter(|request| request.method == method && request.path == path)
            .cloned()
            .collect()
    }
}

pub fn settings() -> Value {
    json!({
        "approvals": "ask",
        "followUp": "steer",
        "capabilitiesOff": ["research"],
        "alwaysAllowedTools": ["gmail_send_message"],
        "dailyLimit": 2.5,
    })
}

#[derive(Default)]
pub struct FakeZumiApi {
    pub url: String,
    pub settings_status: Mutex<Option<StatusCode>>,
    pub always_allow_status: Mutex<Option<StatusCode>>,
    requests: Mutex<Vec<Request>>,
}

fn record_call(api: &FakeZumiApi, method: &str, uri: &Uri, headers: &HeaderMap) {
    api.requests.lock().unwrap().push(Request {
        method: method.into(),
        path: uri.path().to_owned(),
        authorization: headers
            .get("authorization")
            .map_or_else(String::new, |value| value.to_str().unwrap().to_owned()),
        last_event_id: None,
        traceparent: None,
        body: None,
    });
}

async fn user_settings(
    State(api): State<Arc<FakeZumiApi>>,
    uri: Uri,
    headers: HeaderMap,
) -> Response {
    record_call(&api, "GET", &uri, &headers);
    let status = *api.settings_status.lock().unwrap();

    match status {
        Some(status) => status.into_response(),
        None => Json(settings()).into_response(),
    }
}

async fn always_allow(
    State(api): State<Arc<FakeZumiApi>>,
    Path((_, tool)): Path<(Uuid, String)>,
    uri: Uri,
    headers: HeaderMap,
) -> Response {
    record_call(&api, "PUT", &uri, &headers);
    let status = *api.always_allow_status.lock().unwrap();

    match status {
        Some(status) => status.into_response(),
        None => Json(json!([tool])).into_response(),
    }
}

impl FakeZumiApi {
    pub async fn start() -> Arc<Self> {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();

        let api = Arc::new(Self {
            url: format!("http://{}", listener.local_addr().unwrap()),
            ..Self::default()
        });

        let router = Router::new()
            .route("/api/users/{user_id}/settings", get(user_settings))
            .route(
                "/api/users/{user_id}/always-allowed/{tool}",
                put(always_allow),
            )
            .with_state(Arc::clone(&api));

        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        api
    }

    pub fn requests(&self, method: &str, path: &str) -> Vec<Request> {
        self.requests
            .lock()
            .unwrap()
            .iter()
            .filter(|request| request.method == method && request.path == path)
            .cloned()
            .collect()
    }
}
