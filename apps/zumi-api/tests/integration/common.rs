mod accounts;
mod bucket;
mod gitea;

use std::{
    collections::{BTreeMap, HashMap, HashSet},
    convert::Infallible,
    num::NonZeroU16,
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use axum::{
    Form, Json, Router,
    body::{Body, Bytes},
    extract::{Path, RawQuery, State},
    http::{
        HeaderMap, StatusCode, Uri,
        header::{CONTENT_TYPE, RETRY_AFTER},
    },
    response::{IntoResponse, Response},
    routing::{delete, get, post},
};
use futures_util::{StreamExt, stream};
use jsonwebtoken::{Algorithm, DecodingKey, EncodingKey, Header, Validation, decode, encode};
use secrecy::SecretString;
use serde_json::{Value, json};
use sqlx::PgPool;
use tokio::net::TcpListener;
use uuid::Uuid;
use zumi_api::{
    background::Background,
    config::{
        App, Config, Connections, Database, Environment, GiteaServer, HarnessServer, Marketplace,
        Mcp, NatsServer, OAuthClient, OfflineTokenEncryptionKey, Provider, ProviderSettings,
        Rerank, RerankApi, Runs, Schedules, Search, SignIn, Site, Sources, Uploads,
    },
};

pub use accounts::{Acme, FakeAccounts};
pub use bucket::FakeBucket;
pub use gitea::FakeGitea;

const TEST_KEY: &[u8] =
    include_bytes!("../../../../lib/keycloak-auth/tests/fixtures/keys/signing-key.pem");
const TEST_JWK: &str =
    include_str!("../../../../lib/keycloak-auth/tests/fixtures/keys/signing-key.jwk.json");

pub const CLIENT_SECRET: &str = "api-secret";
pub const APP_SECRET: &str = "app-secret";
pub const GITEA_ADMIN: &str = "zumi-admin";
pub const GITEA_PASSWORD: &str = "gitea-password";
pub const REDIRECT_URI: &str = "zumi://auth/callback";

const ARXIV_FEED: &str = r#"<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <id>https://arxiv.org/api/query</id>
  <title>arXiv Query</title>
  <updated>2026-12-10T00:00:00Z</updated>
  <entry>
    <id>http://arxiv.org/abs/2601.00001v1</id>
    <updated>2026-01-01T00:00:00Z</updated>
    <published>2026-01-01T00:00:00Z</published>
    <title>Analytical Engines
  Revisited</title>
    <summary>  Notes on the engine.
</summary>
    <author><name>A. Lovelace</name></author>
    <link href="http://arxiv.org/abs/2601.00001v1" rel="alternate" type="text/html"/>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/2601.00002v1</id>
    <updated>2026-01-02T00:00:00Z</updated>
    <title>Second Paper</title>
    <summary>Second summary.</summary>
  </entry>
</feed>"#;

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
    codes: Mutex<HashMap<String, (Uuid, String, String)>>,
    offline: Mutex<HashMap<String, Uuid>>,
    refreshed_with: Mutex<Vec<String>>,
    disabled: Mutex<HashSet<Uuid>>,
    revoked: Mutex<Vec<String>>,
    scopes_asked: Mutex<Vec<String>>,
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

fn refused(error: &str) -> (StatusCode, Json<Value>) {
    (StatusCode::BAD_REQUEST, Json(json!({ "error": error })))
}

fn exchange(fake: &FakeKeycloak, form: &BTreeMap<String, String>) -> (StatusCode, Json<Value>) {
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

async fn token(
    State(fake): State<Arc<FakeKeycloak>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> (StatusCode, Json<Value>) {
    match form["grant_type"].as_str() {
        "authorization_code" | "refresh_token" if form["client_secret"] != APP_SECRET => {
            refused("unauthorized_client")
        }
        "authorization_code" => fake.redeem(&form),
        "refresh_token" => fake.refresh(&form),
        _ => exchange(&fake, &form),
    }
}

async fn revoke(
    State(fake): State<Arc<FakeKeycloak>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> StatusCode {
    if form["client_secret"] != APP_SECRET {
        return StatusCode::UNAUTHORIZED;
    }

    fake.offline.lock().unwrap().remove(&form["token"]);
    fake.revoked.lock().unwrap().push(form["token"].clone());

    StatusCode::OK
}

impl FakeKeycloak {
    pub async fn start() -> Arc<Self> {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();

        let fake = Arc::new(Self {
            url: format!("http://{}", listener.local_addr().unwrap()),
            refusing: AtomicBool::new(false),
            issued: Mutex::default(),
            codes: Mutex::default(),
            offline: Mutex::default(),
            refreshed_with: Mutex::default(),
            disabled: Mutex::default(),
            revoked: Mutex::default(),
            scopes_asked: Mutex::default(),
        });

        let router = Router::new()
            .route(
                "/realms/zumi/.well-known/openid-configuration",
                get(discovery),
            )
            .route("/realms/zumi/protocol/openid-connect/certs", get(certs))
            .route("/realms/zumi/protocol/openid-connect/token", post(token))
            .route("/realms/zumi/protocol/openid-connect/revoke", post(revoke))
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

    fn tokens(&self, access_token: &str, user: Uuid, scope: &str) -> (StatusCode, Json<Value>) {
        let offline_token = format!("offline-{}", Uuid::new_v4());

        self.offline
            .lock()
            .unwrap()
            .insert(offline_token.clone(), user);

        (
            StatusCode::OK,
            Json(json!({
                "access_token": access_token,
                "expires_in": 300,
                "refresh_token": offline_token,
                "token_type": "Bearer",
                "scope": scope,
            })),
        )
    }

    fn redeem(&self, form: &BTreeMap<String, String>) -> (StatusCode, Json<Value>) {
        let code = self.codes.lock().unwrap().remove(&form["code"]);

        match code {
            Some((user, verifier, scope))
                if verifier == form["code_verifier"] && form["redirect_uri"] == REDIRECT_URI =>
            {
                let token = self.sign(&json!({
                    "aud": ["zumi-mcp", "zumi-api", "zumi-channel"],
                    "sub": user,
                    "azp": "zumi-app",
                    "scope": scope,
                }));

                self.tokens(&token, user, &scope)
            }
            _ => refused("invalid_grant"),
        }
    }

    pub fn run_token(&self, user: Uuid, scope: &str) -> String {
        self.sign(&json!({
            "aud": "zumi-mcp",
            "sub": user,
            "azp": "zumi-app",
            "scope": scope,
        }))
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

    fn refresh(&self, form: &BTreeMap<String, String>) -> (StatusCode, Json<Value>) {
        let scope = form["scope"].clone();
        self.scopes_asked.lock().unwrap().push(scope.clone());

        self.refreshed_with
            .lock()
            .unwrap()
            .push(form["refresh_token"].clone());

        let user = self
            .offline
            .lock()
            .unwrap()
            .get(&form["refresh_token"])
            .copied();

        let Some(user) = user.filter(|user| !self.disabled.lock().unwrap().contains(user)) else {
            return refused("invalid_grant");
        };

        let scopes: Vec<&str> = scope.split(' ').collect();

        if !scopes
            .iter()
            .all(|scope| ["openid", "app", "search", "browse"].contains(scope))
        {
            return refused("invalid_scope");
        }

        let token = if scopes.contains(&"app") {
            self.app_token(user, |claims| claims["scope"] = json!(scope))
        } else {
            self.run_token(user, &scope)
        };

        self.tokens(&token, user, &scope)
    }

    pub fn authorize_scope(&self, user: Uuid, scope: &str) -> (String, String) {
        let (code, verifier) = (Uuid::new_v4().to_string(), Uuid::new_v4().to_string());

        self.codes
            .lock()
            .unwrap()
            .insert(code.clone(), (user, verifier.clone(), scope.into()));

        (code, verifier)
    }

    pub fn authorize(&self, user: Uuid) -> (String, String) {
        self.authorize_scope(user, "openid offline_access app search browse")
    }

    pub fn disable(&self, user: Uuid) {
        self.disabled.lock().unwrap().insert(user);
    }

    pub fn revoked(&self) -> Vec<String> {
        self.revoked.lock().unwrap().clone()
    }

    pub fn refreshed_with(&self) -> Vec<String> {
        self.refreshed_with.lock().unwrap().clone()
    }

    pub fn scopes_asked(&self) -> Vec<String> {
        self.scopes_asked.lock().unwrap().clone()
    }

    pub fn client_token(&self, client: &str) -> String {
        self.sign(&json!({
            "aud": "zumi-api",
            "sub": Uuid::new_v4(),
            "azp": client,
            "client_id": client,
        }))
    }

    pub fn sign_out(&self, user: Uuid) {
        self.issued
            .lock()
            .unwrap()
            .retain(|_, owner| *owner != user);
    }
}

#[derive(Debug, Clone)]
pub struct Request {
    pub path: String,
    pub query: Option<String>,
    pub claims: Value,
    pub headers: HeaderMap,
    pub body: Option<Value>,
}

pub struct FakeHarness {
    pub url: String,
    threads: Mutex<Vec<(Uuid, Value)>>,
    messages: Vec<Value>,
    preferences: Mutex<HashMap<Uuid, Value>>,
    pub answer: Mutex<Option<(StatusCode, &'static str)>>,
    pub run_stopped: AtomicBool,
    pub run_status: Mutex<&'static str>,
    requests: Mutex<Vec<Request>>,
}

impl FakeHarness {
    fn record(
        &self,
        path: String,
        query: Option<String>,
        headers: &HeaderMap,
        body: Option<Value>,
    ) -> Option<Uuid> {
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
            headers: headers.clone(),
            body,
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

    pub fn preferences(&self, user: Uuid) -> Option<Value> {
        self.preferences.lock().unwrap().get(&user).cloned()
    }
}

async fn deep_research(
    State(harness): State<Arc<FakeHarness>>,
    RawQuery(query): RawQuery,
    headers: HeaderMap,
) -> Response {
    harness.record("/deep-research".to_owned(), query, &headers, None);

    harness
        .scripted()
        .unwrap_or_else(|| Json(json!([])).into_response())
}

async fn thread_list(
    State(harness): State<Arc<FakeHarness>>,
    RawQuery(query): RawQuery,
    headers: HeaderMap,
) -> Response {
    let user = harness.record("/threads".to_owned(), query, &headers, None);

    if let Some(answer) = harness.scripted() {
        return answer;
    }

    let threads = harness.threads.lock().unwrap();

    let mine: Vec<&Value> = threads
        .iter()
        .filter(|(owner, _)| Some(*owner) == user)
        .map(|(_, thread)| thread)
        .collect();

    Json(mine).into_response()
}

async fn open_thread(
    State(harness): State<Arc<FakeHarness>>,
    headers: HeaderMap,
    Json(new): Json<Value>,
) -> Response {
    let user = harness
        .record("/threads".to_owned(), None, &headers, Some(new.clone()))
        .unwrap();

    if let Some(answer) = harness.scripted() {
        return answer;
    }

    let mut threads = harness.threads.lock().unwrap();

    let opened = threads.iter().find(|(owner, thread)| {
        *owner == user && thread["kind"] == new["kind"] && thread["subject"] == new["subject"]
    });

    if let Some((_, thread)) = opened {
        return Json(thread.clone()).into_response();
    }

    let thread = json!({
        "id": Uuid::new_v4(),
        "kind": new["kind"],
        "subject": new["subject"],
        "createdAt": "2026-12-10T01:00:00.5Z",
    });

    threads.push((user, thread.clone()));

    Json(thread).into_response()
}

async fn thread_messages(
    State(harness): State<Arc<FakeHarness>>,
    Path(thread_id): Path<String>,
    RawQuery(query): RawQuery,
    headers: HeaderMap,
) -> Response {
    let user = harness.record(
        format!("/threads/{thread_id}/messages"),
        query,
        &headers,
        None,
    );

    if let Some(answer) = harness.scripted() {
        return answer;
    }

    let owned = harness
        .threads
        .lock()
        .unwrap()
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

async fn preferences(State(harness): State<Arc<FakeHarness>>, headers: HeaderMap) -> Response {
    let user = harness
        .record("/preferences".into(), None, &headers, None)
        .unwrap();

    if let Some(answer) = harness.scripted() {
        return answer;
    }

    let saved = harness.preferences(user);

    Json(saved.unwrap_or_else(|| json!({ "followUp": "queue" }))).into_response()
}

async fn set_preferences(
    State(harness): State<Arc<FakeHarness>>,
    headers: HeaderMap,
    Json(preferences): Json<Value>,
) -> Response {
    let user = harness
        .record(
            "/preferences".into(),
            None,
            &headers,
            Some(preferences.clone()),
        )
        .unwrap();

    if let Some(answer) = harness.scripted() {
        return answer;
    }

    harness
        .preferences
        .lock()
        .unwrap()
        .insert(user, preferences.clone());

    Json(preferences).into_response()
}

async fn learner_or_sources(
    State(harness): State<Arc<FakeHarness>>,
    uri: Uri,
    headers: HeaderMap,
    body: Option<Json<Value>>,
) -> Response {
    harness.record(
        uri.path().to_owned(),
        uri.query().map(str::to_owned),
        &headers,
        body.map(|Json(body)| body),
    );

    harness
        .scripted()
        .unwrap_or_else(|| Json(json!([])).into_response())
}

struct Running(Arc<FakeHarness>);

impl Drop for Running {
    fn drop(&mut self) {
        self.0.run_stopped.store(true, Ordering::SeqCst);
    }
}

async fn run_experiment(
    State(harness): State<Arc<FakeHarness>>,
    uri: Uri,
    headers: HeaderMap,
) -> Response {
    harness.record(uri.path().to_owned(), None, &headers, None);

    if let Some(answer) = harness.scripted() {
        return ([(RETRY_AFTER, "5")], answer).into_response();
    }

    let running = Running(harness);
    let started = stream::once(async { Ok::<_, Infallible>("event: started\n\n") });

    let events = started.chain(stream::pending()).inspect(move |_| {
        let _ = &running;
    });

    Body::from_stream(events).into_response()
}

async fn start_run(
    State(harness): State<Arc<FakeHarness>>,
    headers: HeaderMap,
    Json(run): Json<Value>,
) -> Response {
    harness.record("/runs".to_owned(), None, &headers, Some(run));

    if let Some(answer) = harness.scripted() {
        return answer;
    }

    let started = stream::once(async { Ok::<_, Infallible>("event: started\n\n") });

    Body::from_stream(started.chain(stream::pending())).into_response()
}

async fn run_status(
    State(harness): State<Arc<FakeHarness>>,
    uri: Uri,
    headers: HeaderMap,
) -> Json<Value> {
    harness.record(uri.path().to_owned(), None, &headers, None);
    let status = *harness.run_status.lock().unwrap();

    Json(json!({ "status": status }))
}

impl FakeHarness {
    pub async fn start(threads: Vec<(Uuid, Value)>, messages: Vec<Value>) -> Arc<Self> {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();

        let harness = Arc::new(Self {
            url: format!("http://{}", listener.local_addr().unwrap()),
            threads: Mutex::new(threads),
            messages,
            preferences: Mutex::default(),
            answer: Mutex::default(),
            run_stopped: AtomicBool::new(false),
            run_status: Mutex::new("running"),
            requests: Mutex::default(),
        });

        let router = Router::new()
            .route("/runs", post(start_run))
            .route("/runs/{run_id}", get(run_status))
            .route("/threads", get(thread_list).post(open_thread))
            .route("/threads/{thread_id}/messages", get(thread_messages))
            .route("/deep-research", get(deep_research))
            .route("/preferences", get(preferences).put(set_preferences))
            .route("/learner/topics", get(learner_or_sources))
            .route("/learner/quizzes", get(learner_or_sources))
            .route(
                "/learner/quizzes/{quiz_id}/answers",
                post(learner_or_sources),
            )
            .route("/experiments", get(learner_or_sources))
            .route("/experiments/{name}", get(learner_or_sources))
            .route("/experiments/{name}/runs", post(run_experiment))
            .route(
                "/experiments/{name}/note",
                post(learner_or_sources).delete(learner_or_sources),
            )
            .route("/sources", get(learner_or_sources))
            .route("/usage", get(learner_or_sources))
            .route("/approvals", get(learner_or_sources))
            .route("/approvals/always-allowed", get(learner_or_sources))
            .route(
                "/approvals/always-allowed/{tool}",
                delete(learner_or_sources),
            )
            .with_state(Arc::clone(&harness));

        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        harness
    }
}

pub fn search(url: &str) -> Search {
    let provider = |url| ProviderSettings {
        url,
        api_key: SecretString::default(),
    };

    Search {
        priority: vec![
            Provider::Exa,
            Provider::Tavily,
            Provider::Brave,
            Provider::Searxng,
            Provider::PublicSites,
        ],
        providers: BTreeMap::from([
            (Provider::Exa, provider(format!("{url}/exa"))),
            (Provider::Tavily, provider(format!("{url}/tavily"))),
            (Provider::Brave, provider(format!("{url}/brave"))),
            (Provider::Searxng, provider(String::new())),
        ]),
        public_sites: BTreeMap::from([
            (Site::Openalex, format!("{url}/openalex")),
            (Site::Arxiv, format!("{url}/arxiv")),
            (Site::Github, format!("{url}/github")),
            (Site::Wikipedia, format!("{url}/wikipedia")),
            (Site::StackOverflow, format!("{url}/stackexchange")),
        ]),
        default_results: 2,
        max_results: 10,
        max_provider_results: 20,
        rerank_depth: 20,
        highlight_chars: 30,
        max_text_chars: 40,
        timeout: Duration::from_secs(5),
    }
}

fn observability() -> telemetry::Config {
    telemetry::Config {
        service_name: "zumi-api".into(),
        log_level: "info".into(),
        log_format: telemetry::LogFormat::Text,
        tracing_enabled: false,
        trace_level: "info".into(),
        metrics_enabled: false,
        otlp_endpoint: "http://127.0.0.1:9".parse().unwrap(),
    }
}

fn rerank() -> Rerank {
    Rerank {
        url: String::new(),
        api: RerankApi::Tei,
        model: String::new(),
        api_key: SecretString::default(),
        max_chars: 12,
        timeout: Duration::from_secs(5),
    }
}

pub fn config(keycloak: &FakeKeycloak, harness_url: &str, search: Search) -> Config {
    Config {
        app: App {
            env: Environment::Dev,
            host: "127.0.0.1".parse().unwrap(),
            port: NonZeroU16::MIN,
            request_timeout: Duration::from_secs(5),
            client_timeout: Duration::from_secs(5),
            shutdown_timeout: Duration::from_secs(5),
        },
        observability: observability(),
        database: Database {
            url: SecretString::default(),
            schema_name: "zumi_api".into(),
            acquire_timeout: Duration::from_secs(1),
        },
        auth: keycloak_auth::Config {
            url: keycloak.url.parse().unwrap(),
            public_url: keycloak.url.parse().unwrap(),
            realm: "zumi".into(),
            client_id: "zumi-api".into(),
            client_secret: CLIENT_SECRET.into(),
        },
        harness: HarnessServer {
            url: harness_url.parse().unwrap(),
            audience: "zumi-harness".into(),
            answer_timeout: Duration::from_secs(5),
            run_timeout: Duration::from_secs(5),
        },
        nats: NatsServer {
            url: None,
            credentials: None,
            citations_refresh_stream: "citations.refresh".into(),
            citations_refresh_consumer: "zumi-api".into(),
            ack_wait: Duration::from_secs(5),
            retry_every: Duration::from_millis(100),
        },
        mcp: Mcp {
            audience: "zumi-mcp".into(),
            allowed_hosts: vec!["127.0.0.1".into()],
        },
        search,
        rerank: rerank(),
        sign_in: SignIn {
            client_id: "zumi-app".into(),
            client_secret: APP_SECRET.into(),
            offline_token_encryption_key: OfflineTokenEncryptionKey([7; 32]),
            app_scope: "openid app".into(),
            session_idle: Duration::from_hours(720),
        },
        runs: Runs {
            client_id: "zumi-harness".into(),
            max_age: Duration::from_hours(1),
            scopes: vec!["search".into(), "browse".into()],
        },
        schedules: Schedules {
            max_per_user: 3,
            max_task_chars: 100,
            check_every: Duration::from_hours(1),
            start_attempts: 2,
            retry_every: Duration::from_millis(500),
        },
        marketplace: Marketplace {
            catalog: "catalog.yaml".into(),
        },
        connections: Connections {
            timeout: Duration::from_secs(1),
            tools_max_age: Duration::from_hours(1),
            tools_retry_after: Duration::from_mins(1),
            max_result_chars: 40,
            google: OAuthClient {
                client_id: String::new(),
                client_secret: SecretString::default(),
                authorize_url: "http://127.0.0.1:9/auth".parse().unwrap(),
                token_url: "http://127.0.0.1:9/token".parse().unwrap(),
                revoke_url: "http://127.0.0.1:9/revoke".parse().unwrap(),
            },
        },
        gitea: GiteaServer {
            url: "http://127.0.0.1:9".parse().unwrap(),
            username: GITEA_ADMIN.into(),
            password: GITEA_PASSWORD.into(),
            token_ttl: Duration::from_hours(24),
        },
        sources: Sources {
            url: "http://127.0.0.1:9".parse().unwrap(),
            bucket: "zumi-sources".into(),
            region: "auto".into(),
            access_key_id: "key".into(),
            secret_access_key: "secret".into(),
            max_bytes: 64,
            link_ttl: Duration::from_mins(5),
            upload_timeout: Duration::from_secs(5),
        },
        uploads: Uploads {
            max_bytes: 64,
            max_picture_bytes: 16,
        },
    }
}

fn provider_answer(provider: &str) -> (&'static str, String) {
    let json = |value: Value| ("application/json", value.to_string());

    match provider {
        "exa" => json(json!({
            "requestId": "req-1",
            "resolvedSearchType": "neural",
            "results": [
                {
                    "id": "https://exa.example/engine",
                    "title": "The Analytical Engine",
                    "url": "https://exa.example/engine",
                    "publishedDate": "2026-01-01T00:00:00.000Z",
                    "author": null,
                    "highlights": ["The Analytical Engine was a proposed mechanical computer.", "Babbage designed it."]
                },
                { "id": "https://exa.example/untitled", "title": null, "url": "https://exa.example/untitled" }
            ],
            "costDollars": { "total": 0.005 }
        })),
        "tavily" => json(json!({
            "query": "engine",
            "answer": null,
            "images": [],
            "results": [
                {
                    "title": "Tavily result",
                    "url": "https://tavily.example/a",
                    "content": "A passage about the engine [...] Another passage",
                    "score": 0.81,
                    "raw_content": null,
                    "favicon": "https://tavily.example/favicon.ico"
                }
            ],
            "response_time": "1.67",
            "request_id": "req-2"
        })),
        "brave" => json(json!({
            "type": "search",
            "query": { "original": "engine" },
            "web": {
                "type": "search",
                "results": [
                    { "title": "Brave result", "url": "https://brave.example/a", "description": "A <strong>snippet</strong>", "age": "1 day ago" }
                ]
            }
        })),
        "searxng" => json(json!({
            "query": "engine",
            "number_of_results": 0,
            "results": [
                { "url": "https://searx.example/a", "title": "SearXNG result", "content": "A metasearch snippet", "engine": "duckduckgo", "score": 1.0 }
            ],
            "answers": [],
            "suggestions": []
        })),
        "openalex" => json(json!({
            "meta": { "count": 2, "db_response_time_ms": 10, "page": 1, "per_page": 2 },
            "results": [
                {
                    "id": "https://openalex.org/W1",
                    "doi": "https://doi.org/10.1000/engine",
                    "display_name": "Sketch of the Analytical Engine",
                    "publication_year": 1843,
                    "abstract_inverted_index": { "engine": [2], "The": [0], "analytical": [1] }
                },
                { "id": "https://openalex.org/W2", "doi": null, "display_name": "Notes", "abstract_inverted_index": null }
            ]
        })),
        "arxiv" => ("application/atom+xml; charset=utf-8", ARXIV_FEED.to_owned()),
        "github" => json(json!({
            "total_count": 1,
            "incomplete_results": false,
            "items": [
                { "id": 1, "full_name": "babbage/engine", "html_url": "https://github.com/babbage/engine", "description": "An engine emulator", "stargazers_count": 3 }
            ]
        })),
        "wikipedia" => json(json!({
            "pages": [
                { "id": 1, "key": "Analytical_engine?", "title": "Analytical engine", "excerpt": "<span class=\"searchmatch\">Analytical</span> engine", "description": "Proposed mechanical computer", "thumbnail": null }
            ]
        })),
        _ => json(json!({
            "items": [
                { "title": "How did the engine loop?", "link": "https://stackoverflow.com/q/1", "score": 7, "is_answered": true, "tags": ["history"] }
            ],
            "has_more": false,
            "quota_max": 300,
            "quota_remaining": 299
        })),
    }
}

#[derive(Debug, Clone)]
pub struct Asked {
    pub provider: &'static str,
    pub query: Option<String>,
    pub headers: HeaderMap,
    pub body: Option<Value>,
}

#[derive(Clone)]
enum Script {
    Fail(StatusCode),
    Answer(Value),
    Hang,
}

pub struct FakeProviders {
    pub url: String,
    scripts: Mutex<HashMap<&'static str, Script>>,
    asked: Mutex<Vec<Asked>>,
}

impl FakeProviders {
    async fn answer(
        &self,
        provider: &'static str,
        query: Option<String>,
        headers: HeaderMap,
        body: &[u8],
    ) -> Response {
        let body: Option<Value> = serde_json::from_slice(body).ok();

        self.asked.lock().unwrap().push(Asked {
            provider,
            query,
            headers,
            body: body.clone(),
        });

        let script = self.scripts.lock().unwrap().get(provider).cloned();

        match script {
            Some(Script::Fail(status)) => {
                (status, Json(json!({ "error": "scripted" }))).into_response()
            }
            Some(Script::Answer(answer)) => Json(answer).into_response(),
            Some(Script::Hang) => std::future::pending().await,
            None if provider == "rerank" => {
                let texts = body.map_or(0, |body| body["texts"].as_array().unwrap().len());

                let ranks: Vec<Value> = (0..texts)
                    .rev()
                    .map(|index| json!({ "index": index, "score": index }))
                    .collect();

                Json(ranks).into_response()
            }
            None if provider == "cohere_rerank" => {
                let documents = body.map_or(0, |body| body["documents"].as_array().unwrap().len());

                let results: Vec<Value> = (0..documents)
                    .map(|index| json!({ "index": index, "relevance_score": index }))
                    .collect();

                Json(json!({ "results": results })).into_response()
            }
            None => {
                let (content_type, body) = provider_answer(provider);
                ([(CONTENT_TYPE, content_type)], body).into_response()
            }
        }
    }

    pub async fn start() -> Arc<Self> {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();

        let fake = Arc::new(Self {
            url: format!("http://{}", listener.local_addr().unwrap()),
            scripts: Mutex::default(),
            asked: Mutex::default(),
        });

        let answering = |provider: &'static str| {
            move |State(fake): State<Arc<Self>>,
                  RawQuery(query): RawQuery,
                  headers: HeaderMap,
                  body: Bytes| async move {
                fake.answer(provider, query, headers, &body).await
            }
        };

        let router = Router::new()
            .route("/exa/search", post(answering("exa")))
            .route("/tavily/search", post(answering("tavily")))
            .route("/tei/rerank", post(answering("rerank")))
            .route("/cohere/rerank", post(answering("cohere_rerank")))
            .route("/brave/res/v1/web/search", get(answering("brave")))
            .route("/searxng/search", get(answering("searxng")))
            .route("/openalex/works", get(answering("openalex")))
            .route("/arxiv/api/query", get(answering("arxiv")))
            .route("/github/search/repositories", get(answering("github")))
            .route(
                "/wikipedia/w/rest.php/v1/search/page",
                get(answering("wikipedia")),
            )
            .route(
                "/stackexchange/2.3/search/advanced",
                get(answering("stackexchange")),
            )
            .with_state(Arc::clone(&fake));

        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        fake
    }

    pub fn fail(&self, provider: &'static str, status: StatusCode) {
        self.scripts
            .lock()
            .unwrap()
            .insert(provider, Script::Fail(status));
    }

    pub fn answer_with(&self, provider: &'static str, answer: Value) {
        self.scripts
            .lock()
            .unwrap()
            .insert(provider, Script::Answer(answer));
    }

    pub fn hang(&self, provider: &'static str) {
        self.scripts.lock().unwrap().insert(provider, Script::Hang);
    }

    pub fn asked(&self) -> Vec<Asked> {
        self.asked.lock().unwrap().clone()
    }

    pub fn asked_providers(&self) -> Vec<&'static str> {
        self.asked().iter().map(|asked| asked.provider).collect()
    }
}

pub fn router_with(
    config: Config,
    pool: PgPool,
    background: &Background,
) -> anyhow::Result<Router> {
    let providers = zumi_api::providers(&config.connections)?;

    zumi_api::server::build(config, pool, providers, background)
}

pub fn router(config: Config, pool: PgPool) -> anyhow::Result<Router> {
    router_with(config, pool, &Background::default())
}
