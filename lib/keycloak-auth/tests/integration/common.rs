use std::{
    collections::BTreeMap,
    sync::{Arc, Mutex},
    time::{SystemTime, UNIX_EPOCH},
};

use axum::{
    Form, Json, Router,
    extract::State,
    http::StatusCode,
    routing::{get, post},
};
use jsonwebtoken::{Algorithm, EncodingKey, Header, encode};
use keycloak_auth::{Config, Keycloak};
use serde_json::{Value, json};
use tokio::net::TcpListener;

const PUBLIC_URL: &str = "https://keycloak.example";
const ISSUER: &str = "https://keycloak.example/realms/zumi";

pub struct FakeKeycloak {
    pub url: String,
    pub exchanges: Mutex<Vec<BTreeMap<String, String>>>,
    pub refusal: Option<Value>,
    pub expires_in: u64,
}

async fn discovery(State(fake): State<Arc<FakeKeycloak>>) -> Json<Value> {
    let endpoints = format!("{}/realms/zumi/protocol/openid-connect", fake.url);
    Json(json!({
        "issuer": ISSUER,
        "authorization_endpoint": format!("{endpoints}/auth"),
        "token_endpoint": format!("{endpoints}/token"),
        "jwks_uri": format!("{endpoints}/certs"),
        "response_types_supported": ["code"],
        "subject_types_supported": ["public"],
        "id_token_signing_alg_values_supported": ["RS256"],
    }))
}

async fn certs() -> Json<Value> {
    let jwk: Value =
        serde_json::from_str(include_str!("../fixtures/keys/signing-key.jwk.json")).unwrap();
    Json(json!({ "keys": [jwk] }))
}

async fn token(
    State(fake): State<Arc<FakeKeycloak>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> (StatusCode, Json<Value>) {
    let access_token = if form["grant_type"] == "client_credentials" {
        format!("client-token-{}", fake.exchanges.lock().unwrap().len())
    } else {
        "exchanged-token".to_owned()
    };
    fake.exchanges.lock().unwrap().push(form);
    if let Some(refusal) = &fake.refusal {
        return (StatusCode::BAD_REQUEST, Json(refusal.clone()));
    }
    (
        StatusCode::OK,
        Json(json!({
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": fake.expires_in,
        })),
    )
}

async fn start(refusal: Option<Value>, expires_in: u64) -> Arc<FakeKeycloak> {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let fake = Arc::new(FakeKeycloak {
        url: format!("http://{}", listener.local_addr().unwrap()),
        exchanges: Mutex::default(),
        refusal,
        expires_in,
    });
    let app = Router::new()
        .route(
            "/realms/zumi/.well-known/openid-configuration",
            get(discovery),
        )
        .route("/realms/zumi/protocol/openid-connect/certs", get(certs))
        .route("/realms/zumi/protocol/openid-connect/token", post(token))
        .with_state(fake.clone());
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    fake
}

pub async fn start_fake(refusal: Option<Value>) -> Arc<FakeKeycloak> {
    start(refusal, 300).await
}

pub async fn start_fake_expiring_in(expires_in: u64) -> Arc<FakeKeycloak> {
    start(None, expires_in).await
}

pub fn keycloak(fake: &Arc<FakeKeycloak>) -> Keycloak {
    Keycloak::new(
        Config {
            url: fake.url.parse().unwrap(),
            public_url: PUBLIC_URL.parse().unwrap(),
            realm: "zumi".into(),
            client_id: "zumi-channel".into(),
            client_secret: "s3cret".into(),
        },
        reqwest::Client::new(),
    )
    .unwrap()
}

pub fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs()
}

pub fn sign_with(algorithm: Algorithm, edit: impl FnOnce(&mut Value)) -> String {
    let now = now();
    let mut claims = json!({
        "iss": ISSUER,
        "aud": "zumi-channel",
        "sub": "6f1c1b0e-7a52-4a43-9c47-0a6b7a1f2e10",
        "azp": "zumi-app",
        "typ": "Bearer",
        "jti": "token-id",
        "iat": now,
        "exp": now + 300,
    });
    edit(&mut claims);
    let mut header = Header::new(algorithm);
    header.kid = Some("test-key".into());
    let key =
        EncodingKey::from_rsa_pem(include_bytes!("../fixtures/keys/signing-key.pem")).unwrap();
    encode(&header, &claims, &key).unwrap()
}

pub fn sign(edit: impl FnOnce(&mut Value)) -> String {
    sign_with(Algorithm::RS256, edit)
}
