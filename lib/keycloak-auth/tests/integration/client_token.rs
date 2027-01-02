use std::collections::BTreeMap;

use axum::http::StatusCode;
use keycloak_auth::ClientTokenError;
use serde_json::json;

use crate::common::{keycloak, start_fake, start_fake_expiring_in};

#[tokio::test]
async fn client_token_posts_the_client_credentials_form_and_reuses_the_token() {
    let fake = start_fake(None).await;
    let keycloak = keycloak(&fake);

    let first = keycloak.client_token().await.unwrap();
    let again = keycloak.client_token().await.unwrap();

    assert_eq!(first.as_str(), "client-token-0");
    assert_eq!(again.as_str(), "client-token-0");
    let expected = BTreeMap::from([
        ("grant_type".into(), "client_credentials".into()),
        ("client_id".into(), "zumi-channel".into()),
        ("client_secret".into(), "s3cret".into()),
    ]);
    assert_eq!(*fake.exchanges.lock().unwrap(), vec![expected]);
}

#[tokio::test]
async fn client_token_fetches_a_new_token_once_the_cached_one_nears_expiry() {
    let fake = start_fake_expiring_in(30).await;
    let keycloak = keycloak(&fake);

    let first = keycloak.client_token().await.unwrap();
    let renewed = keycloak.client_token().await.unwrap();

    assert_eq!(first.as_str(), "client-token-0");
    assert_eq!(renewed.as_str(), "client-token-1");
}

#[tokio::test]
async fn client_token_shares_its_cache_with_another_audience() {
    let fake = start_fake(None).await;
    let keycloak = keycloak(&fake);

    keycloak.client_token().await.unwrap();
    let shared = keycloak
        .with_audience("zumi-mcp")
        .unwrap()
        .client_token()
        .await
        .unwrap();

    assert_eq!(shared.as_str(), "client-token-0");
    assert_eq!(fake.exchanges.lock().unwrap().len(), 1);
}

#[tokio::test]
async fn client_token_returns_a_refusal_as_refused_and_caches_nothing() {
    let refusal = json!({ "error": "unauthorized_client" });
    let fake = start_fake(Some(refusal)).await;
    let keycloak = keycloak(&fake);

    let error = keycloak.client_token().await.unwrap_err();
    keycloak.client_token().await.unwrap_err();

    assert!(matches!(
        error,
        ClientTokenError::Refused {
            status: StatusCode::BAD_REQUEST,
            ..
        }
    ));
    assert_eq!(fake.exchanges.lock().unwrap().len(), 2);
}
