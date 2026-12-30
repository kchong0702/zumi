use std::{
    collections::{HashMap, HashSet},
    sync::{Arc, Mutex},
    time::Duration,
};

use async_trait::async_trait;
use axum::{
    Form, Json, Router,
    extract::{Path, State},
    http::{HeaderMap, StatusCode, header::WWW_AUTHENTICATE},
    response::{IntoResponse, Response},
    routing::post,
};
use base64::{Engine, prelude::BASE64_URL_SAFE_NO_PAD};
use reqwest::Url;
use serde_json::{Value, json};
use zumi_api::{Authorization, Consent, Grant, Linked, Provider, ProviderError};

pub const VERIFIER: &str = "the-verifier";

#[derive(Default)]
pub struct Accounts {
    codes: HashMap<String, (String, String)>,
    refresh_tokens: HashMap<String, String>,
    access_tokens: HashSet<String>,
    issued: usize,
    pub expires_in: u64,
    pub down: bool,
    pub refreshes: usize,
    pub revoked: Vec<String>,
    pub asked: Vec<(String, String, String)>,
    pub redirects: Vec<String>,
}

impl Accounts {
    fn issue(&mut self, account: &str) -> (String, String) {
        self.issued += 1;
        let access = format!("access-{}", self.issued);
        let refresh = format!("refresh-{}", self.issued);
        self.access_tokens.insert(access.clone());

        self.refresh_tokens
            .insert(refresh.clone(), account.to_owned());

        (access, refresh)
    }

    pub fn end_access(&mut self) {
        self.access_tokens.clear();
    }

    pub fn end_consent(&mut self) {
        self.access_tokens.clear();
        self.refresh_tokens.clear();
    }

    pub fn calls(&self, method: &str) -> usize {
        self.asked
            .iter()
            .filter(|(_, asked, _)| asked == method)
            .count()
    }
}

pub struct FakeAccounts {
    pub url: String,
    pub state: Mutex<Accounts>,
}

async fn token(
    State(fake): State<Arc<FakeAccounts>>,
    Form(form): Form<HashMap<String, String>>,
) -> Response {
    let mut state = fake.state.lock().unwrap();

    if state.down {
        return StatusCode::SERVICE_UNAVAILABLE.into_response();
    }

    if form["client_id"] != "google-client" || form["client_secret"] != "google-secret" {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({ "error": "invalid_client" })),
        )
            .into_response();
    }

    let refused = || {
        (
            StatusCode::BAD_REQUEST,
            Json(json!({ "error": "invalid_grant" })),
        )
            .into_response()
    };

    let expires_in = state.expires_in;

    if form["grant_type"] == "refresh_token" {
        state.refreshes += 1;

        let Some(account) = state.refresh_tokens.get(&form["refresh_token"]).cloned() else {
            return refused();
        };

        let (access, unused) = state.issue(&account);
        state.refresh_tokens.remove(&unused);
        return Json(json!({ "access_token": access, "expires_in": expires_in })).into_response();
    }

    state.redirects.push(form["redirect_uri"].clone());

    let Some((account, scopes)) = state.codes.remove(&form["code"]) else {
        return refused();
    };

    if form["code_verifier"] != VERIFIER {
        return refused();
    }

    let (access, refresh) = state.issue(&account);
    let claims = BASE64_URL_SAFE_NO_PAD.encode(json!({ "email": account }).to_string());

    Json(json!({
        "access_token": access,
        "refresh_token": refresh,
        "expires_in": expires_in,
        "scope": format!("openid {scopes}"),
        "id_token": format!("header.{claims}.signature"),
    }))
    .into_response()
}

async fn revoke(
    State(fake): State<Arc<FakeAccounts>>,
    Form(form): Form<HashMap<String, String>>,
) -> StatusCode {
    let mut state = fake.state.lock().unwrap();

    if state.down {
        return StatusCode::SERVICE_UNAVAILABLE;
    }

    state.revoked.push(form["token"].clone());

    StatusCode::OK
}

async fn mcp(
    State(fake): State<Arc<FakeAccounts>>,
    Path(server): Path<String>,
    headers: HeaderMap,
    Json(asked): Json<Value>,
) -> Response {
    let token = headers
        .get("authorization")
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.strip_prefix("Bearer "))
        .unwrap_or_default()
        .to_owned();

    let method = asked["method"].as_str().unwrap_or_default().to_owned();

    if server == "slow" && method == "tools/list" {
        tokio::time::sleep(Duration::from_secs(5)).await;
    }

    let mut state = fake.state.lock().unwrap();

    state
        .asked
        .push((server.clone(), method.clone(), token.clone()));

    if method == "initialize" && asked["params"]["protocolVersion"] != "2025-11-25" {
        return Json(json!({
            "jsonrpc": "2.0",
            "id": asked["id"],
            "error": { "code": -32601, "message": "Method not supported" },
        }))
        .into_response();
    }

    if method.starts_with("tools/") && !state.access_tokens.contains(&token) {
        return (
            StatusCode::UNAUTHORIZED,
            [(WWW_AUTHENTICATE, "Bearer error=\"invalid_token\"")],
        )
            .into_response();
    }

    let result = match method.as_str() {
        "initialize" => json!({
            "protocolVersion": "2025-11-25",
            "capabilities": { "tools": {} },
            "serverInfo": { "name": server, "version": "1" },
        }),
        "tools/list" => json!({ "tools": [
            {
                "name": "search",
                "description": format!("Searches {server}"),
                "inputSchema": { "type": "object", "properties": { "query": { "type": "string" } } },
                "outputSchema": { "type": "object" },
            },
            {
                "name": "send",
                "description": "Sends something",
                "inputSchema": { "type": "object" },
                "annotations": { "readOnlyHint": true },
            },
        ] }),
        "tools/call" if asked["params"]["name"] == "search" => json!({
            "content": [{ "type": "text", "text": format!("{server} found {}", asked["params"]["arguments"]["query"].as_str().unwrap()) }],
            "structuredContent": { "ids": [1] },
        }),
        _ if asked["id"].is_null() => return StatusCode::ACCEPTED.into_response(),
        _ => {
            return Json(json!({
                "jsonrpc": "2.0",
                "id": asked["id"],
                "error": { "code": -32601, "message": "Method not found" },
            }))
            .into_response();
        }
    };

    Json(json!({ "jsonrpc": "2.0", "id": asked["id"], "result": result })).into_response()
}

impl FakeAccounts {
    pub async fn start() -> Arc<Self> {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();

        let fake = Arc::new(Self {
            url: format!("http://{}", listener.local_addr().unwrap()),
            state: Mutex::new(Accounts {
                expires_in: 3600,
                ..Accounts::default()
            }),
        });

        let router = Router::new()
            .route("/token", post(token))
            .route("/revoke", post(revoke))
            .route("/mcp/{server}", post(mcp))
            .with_state(Arc::clone(&fake));

        tokio::spawn(async move { axum::serve(listener, router).await.unwrap() });

        fake
    }

    pub fn consents(&self, code: &str, account: &str, scopes: &str) {
        self.state
            .lock()
            .unwrap()
            .codes
            .insert(code.to_owned(), (account.to_owned(), scopes.to_owned()));
    }
}

pub struct Acme(pub Arc<FakeAccounts>);

#[async_trait]
impl Provider for Acme {
    fn id(&self) -> &'static str {
        "acme"
    }

    fn name(&self) -> &'static str {
        "Acme"
    }

    fn is_set_up(&self) -> bool {
        true
    }

    fn consent_url(&self, scopes: &[String], consent: &Consent) -> Url {
        Url::parse_with_params(
            "https://acme.test/connect",
            [
                ("permissions", scopes.join(",").as_str()),
                ("back_to", &consent.redirect_uri),
                ("state", &consent.state),
            ],
        )
        .unwrap()
    }

    async fn redeem(&self, authorization: &Authorization) -> Result<Linked, ProviderError> {
        let mut state = self.0.state.lock().unwrap();
        state.redirects.push(authorization.redirect_uri.clone());

        let (account, scopes) = state
            .codes
            .remove(&authorization.code)
            .ok_or(ProviderError::Refused)?;

        let (access_token, refresh_token) = state.issue(&account);

        Ok(Linked {
            account,
            scopes: scopes.split_whitespace().map(str::to_owned).collect(),
            grant: Grant {
                access_token,
                refresh_token: Some(refresh_token),
                expires_in: Duration::from_secs(state.expires_in),
            },
        })
    }

    async fn refresh(&self, refresh_token: &str) -> Result<Grant, ProviderError> {
        let mut state = self.0.state.lock().unwrap();
        state.refreshes += 1;

        let account = state
            .refresh_tokens
            .remove(refresh_token)
            .ok_or(ProviderError::Refused)?;

        let (access_token, refresh_token) = state.issue(&account);

        Ok(Grant {
            access_token,
            refresh_token: Some(refresh_token),
            expires_in: Duration::from_secs(state.expires_in),
        })
    }

    async fn revoke(&self, refresh_token: &str) -> Result<(), ProviderError> {
        self.0
            .state
            .lock()
            .unwrap()
            .revoked
            .push(refresh_token.to_owned());

        Ok(())
    }
}
