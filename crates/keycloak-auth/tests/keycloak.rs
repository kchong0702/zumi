use std::{
    collections::BTreeMap,
    sync::{Arc, Mutex},
    time::{SystemTime, UNIX_EPOCH},
};

use axum::{
    Form, Json, Router,
    body::{Body, to_bytes},
    extract::State,
    http::{
        Request, StatusCode,
        header::{AUTHORIZATION, WWW_AUTHENTICATE},
    },
    routing::{get, post},
};
use jsonwebtoken::{Algorithm, EncodingKey, Header, encode};
use keycloak_auth::{Config, ExchangeError, Keycloak, User, VerifyError};
use serde_json::{Value, json};
use tokio::net::TcpListener;
use tower::ServiceExt;
use uuid::Uuid;

const PUBLIC_URL: &str = "https://keycloak.example";
const ISSUER: &str = "https://keycloak.example/realms/zumi";

struct FakeKeycloak {
    url: String,
    exchanges: Mutex<Vec<BTreeMap<String, String>>>,
    refusal: Option<Value>,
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
    let jwk: Value = serde_json::from_str(include_str!("fixtures/test-jwk.json")).unwrap();
    Json(json!({ "keys": [jwk] }))
}

async fn token(
    State(fake): State<Arc<FakeKeycloak>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> (StatusCode, Json<Value>) {
    fake.exchanges.lock().unwrap().push(form);
    if let Some(refusal) = &fake.refusal {
        return (StatusCode::BAD_REQUEST, Json(refusal.clone()));
    }
    (
        StatusCode::OK,
        Json(json!({ "access_token": "exchanged-token", "token_type": "Bearer" })),
    )
}

async fn start_fake(refusal: Option<Value>) -> Arc<FakeKeycloak> {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let fake = Arc::new(FakeKeycloak {
        url: format!("http://{}", listener.local_addr().unwrap()),
        exchanges: Mutex::default(),
        refusal,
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

fn keycloak(fake: &Arc<FakeKeycloak>) -> Keycloak {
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

fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs()
}

fn sign_with(algorithm: Algorithm, edit: impl FnOnce(&mut Value)) -> String {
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
    let key = EncodingKey::from_rsa_pem(include_bytes!("fixtures/test-key.pem")).unwrap();
    encode(&header, &claims, &key).unwrap()
}

fn sign(edit: impl FnOnce(&mut Value)) -> String {
    sign_with(Algorithm::RS256, edit)
}

#[tokio::test]
async fn verify_returns_the_user_for_a_valid_token() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|_| {});

    let user = keycloak.verify(&token).await.unwrap();

    assert_eq!(
        user.id,
        Uuid::parse_str("6f1c1b0e-7a52-4a43-9c47-0a6b7a1f2e10").unwrap()
    );
    assert_eq!(user.token.as_str(), token);
}

#[tokio::test]
async fn verify_returns_when_the_token_expires() {
    let keycloak = keycloak(&start_fake(None).await);
    let expires = now() + 120;
    let token = sign(|claims| claims["exp"] = json!(expires));

    let user = keycloak.verify(&token).await.unwrap();

    assert_eq!(
        user.expires_at.unix_timestamp(),
        i64::try_from(expires).unwrap()
    );
}

#[tokio::test]
async fn verify_rejects_an_expired_token() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| claims["exp"] = json!(now() - 3600));

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::Invalid(_))));
}

#[tokio::test]
async fn verify_rejects_the_wrong_audience() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| claims["aud"] = json!("zumi-harness"));

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::Invalid(_))));
}

#[tokio::test]
async fn verify_rejects_the_wrong_issuer() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| claims["iss"] = json!("https://evil.example/realms/zumi"));

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::Invalid(_))));
}

#[tokio::test]
async fn verify_rejects_a_sub_that_is_not_a_uuid() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| claims["sub"] = json!("not-a-uuid"));

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::NotAUser)));
}

#[tokio::test]
async fn verify_rejects_a_service_account_token() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| claims["client_id"] = json!("zumi-harness"));

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::NotAUser)));
}

#[tokio::test]
async fn verify_returns_the_token_scopes() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| claims["scope"] = json!("openid  search"));

    let user = keycloak.verify(&token).await.unwrap();

    assert_eq!(user.scopes, ["openid", "search"]);
}

#[tokio::test]
async fn for_audience_accepts_only_tokens_for_that_audience() {
    let keycloak = keycloak(&start_fake(None).await);
    let hub = keycloak.for_audience("zumi-hub").unwrap();
    let hub_token = sign(|claims| claims["aud"] = json!("zumi-hub"));

    assert!(hub.verify(&hub_token).await.is_ok());
    assert!(matches!(
        hub.verify(&sign(|_| {})).await,
        Err(VerifyError::Invalid(_))
    ));
    assert!(matches!(
        keycloak.verify(&hub_token).await,
        Err(VerifyError::Invalid(_))
    ));
}

#[tokio::test]
async fn verify_client_returns_the_service_account_client() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| {
        claims["client_id"] = json!("zumi-harness");
        claims["azp"] = json!("zumi-harness");
    });

    assert_eq!(
        keycloak.verify_client(&token).await.unwrap(),
        "zumi-harness"
    );
    assert!(matches!(
        keycloak.verify_client(&sign(|_| {})).await,
        Err(VerifyError::NotAClient)
    ));
    assert!(matches!(
        keycloak
            .verify_client(&sign(|claims| {
                claims["client_id"] = json!("zumi-harness");
                claims["aud"] = json!("zumi-hub");
            }))
            .await,
        Err(VerifyError::Invalid(_))
    ));
}

#[tokio::test]
async fn verify_rejects_a_token_without_an_audience() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| {
        claims.as_object_mut().unwrap().remove("aud");
    });

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::Invalid(_))));
}

#[tokio::test]
async fn verify_rejects_an_id_token() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| claims["typ"] = json!("ID"));

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::Invalid(_))));
}

#[tokio::test]
async fn verify_rejects_a_token_not_valid_yet() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| claims["nbf"] = json!(now() + 3600));

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::Invalid(_))));
}

#[tokio::test]
async fn verify_rejects_an_algorithm_other_than_rs256() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign_with(Algorithm::RS384, |_| {});

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::Invalid(_))));
}

async fn whoami(user: User) -> String {
    user.id.to_string()
}

#[tokio::test]
async fn the_user_extractor_checks_the_bearer_header() {
    let keycloak = Arc::new(keycloak(&start_fake(None).await));
    let app = Router::new().route("/me", get(whoami)).with_state(keycloak);

    let missing = app
        .clone()
        .oneshot(Request::get("/me").body(Body::empty()).unwrap())
        .await
        .unwrap();
    assert_eq!(missing.status(), StatusCode::UNAUTHORIZED);
    assert_eq!(missing.headers()[WWW_AUTHENTICATE], "Bearer");

    let request = Request::get("/me")
        .header(AUTHORIZATION, format!("Bearer {}", sign(|_| {})))
        .body(Body::empty())
        .unwrap();
    let signed_in = app.oneshot(request).await.unwrap();
    assert_eq!(signed_in.status(), StatusCode::OK);
    let body = to_bytes(signed_in.into_body(), usize::MAX).await.unwrap();
    assert_eq!(body, "6f1c1b0e-7a52-4a43-9c47-0a6b7a1f2e10");
}

#[tokio::test]
async fn exchange_posts_the_token_exchange_form_and_returns_the_issued_token() {
    let fake = start_fake(None).await;
    let keycloak = keycloak(&fake);
    let token = sign(|_| {});
    let user = keycloak.verify(&token).await.unwrap();

    let issued = keycloak.exchange(&user, "zumi-harness").await.unwrap();

    assert_eq!(issued.as_str(), "exchanged-token");
    let exchanges = fake.exchanges.lock().unwrap();
    let expected = BTreeMap::from([
        (
            "grant_type".into(),
            "urn:ietf:params:oauth:grant-type:token-exchange".into(),
        ),
        ("subject_token".into(), token),
        (
            "subject_token_type".into(),
            "urn:ietf:params:oauth:token-type:access_token".into(),
        ),
        ("audience".into(), "zumi-harness".into()),
        ("client_id".into(), "zumi-channel".into()),
        ("client_secret".into(), "s3cret".into()),
    ]);
    assert_eq!(*exchanges, vec![expected]);
}

#[tokio::test]
async fn exchange_tells_a_signed_out_user_from_a_refused_audience() {
    let revoked = json!({ "error": "invalid_request", "error_description": "Invalid token" });
    let misconfigured = json!({
        "error": "invalid_request",
        "error_description": "Requested audience not available: zumi-connectors",
    });

    for (refusal, token_invalid) in [(revoked, true), (misconfigured, false)] {
        let keycloak = keycloak(&start_fake(Some(refusal.clone())).await);
        let user = keycloak.verify(&sign(|_| {})).await.unwrap();

        let error = keycloak.exchange(&user, "zumi-harness").await.unwrap_err();

        assert!(
            matches!(
                error,
                ExchangeError::Refused {
                    status: StatusCode::BAD_REQUEST,
                    ..
                }
            ),
            "{refusal}"
        );
        assert_eq!(error.token_invalid(), token_invalid, "{refusal}");
    }
}
