use std::collections::BTreeMap;

use axum::http::StatusCode;
use keycloak_auth::ExchangeError;
use serde_json::json;

use crate::support::{keycloak, sign, start_fake};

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
async fn exchange_returns_invalid_token_when_keycloak_no_longer_accepts_it() {
    let refusal = json!({ "error": "invalid_request", "error_description": "Invalid token" });
    let keycloak = keycloak(&start_fake(Some(refusal)).await);
    let user = keycloak.verify(&sign(|_| {})).await.unwrap();

    let error = keycloak.exchange(&user, "zumi-harness").await.unwrap_err();

    assert!(matches!(error, ExchangeError::InvalidToken));
}

#[tokio::test]
async fn exchange_returns_any_other_refusal_as_refused() {
    let refusal = json!({
        "error": "invalid_request",
        "error_description": "Requested audience not available: zumi-connectors",
    });
    let keycloak = keycloak(&start_fake(Some(refusal)).await);
    let user = keycloak.verify(&sign(|_| {})).await.unwrap();

    let error = keycloak.exchange(&user, "zumi-harness").await.unwrap_err();

    assert!(matches!(
        error,
        ExchangeError::Refused {
            status: StatusCode::BAD_REQUEST,
            ..
        }
    ));
}
