use std::sync::Arc;

use axum::{
    Router,
    body::{Body, to_bytes},
    http::{
        Request, StatusCode,
        header::{AUTHORIZATION, WWW_AUTHENTICATE},
    },
    routing::get,
};
use jsonwebtoken::Algorithm;
use keycloak_auth::{User, VerifyError};
use serde_json::json;
use tower::ServiceExt;
use uuid::Uuid;

use crate::common::{keycloak, now, sign, sign_with, start_fake};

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
async fn a_printed_user_does_not_show_the_token() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|_| {});

    let user = keycloak.verify(&token).await.unwrap();

    assert!(!format!("{user:?}").contains(&token));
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

    assert!(matches!(result, Err(VerifyError::InvalidToken(_))));
}

#[tokio::test]
async fn verify_rejects_the_wrong_audience() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| claims["aud"] = json!("zumi-harness"));

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::InvalidToken(_))));
}

#[tokio::test]
async fn verify_rejects_the_wrong_issuer() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| claims["iss"] = json!("https://evil.example/realms/zumi"));

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::InvalidToken(_))));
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
async fn with_audience_accepts_only_tokens_for_that_audience() {
    let keycloak = keycloak(&start_fake(None).await);
    let hub = keycloak.with_audience("zumi-hub").unwrap();
    let hub_token = sign(|claims| claims["aud"] = json!("zumi-hub"));

    assert!(hub.verify(&hub_token).await.is_ok());
    assert!(matches!(
        hub.verify(&sign(|_| {})).await,
        Err(VerifyError::InvalidToken(_))
    ));
    assert!(matches!(
        keycloak.verify(&hub_token).await,
        Err(VerifyError::InvalidToken(_))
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
        Err(VerifyError::InvalidToken(_))
    ));
}

#[tokio::test]
async fn verify_rejects_a_token_without_an_audience() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| {
        claims.as_object_mut().unwrap().remove("aud");
    });

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::InvalidToken(_))));
}

#[tokio::test]
async fn verify_rejects_an_id_token() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| claims["typ"] = json!("ID"));

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::InvalidToken(_))));
}

#[tokio::test]
async fn verify_rejects_a_token_not_valid_yet() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign(|claims| claims["nbf"] = json!(now() + 3600));

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::InvalidToken(_))));
}

#[tokio::test]
async fn verify_rejects_an_algorithm_other_than_rs256() {
    let keycloak = keycloak(&start_fake(None).await);
    let token = sign_with(Algorithm::RS384, |_| {});

    let result = keycloak.verify(&token).await;

    assert!(matches!(result, Err(VerifyError::InvalidToken(_))));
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
