use jsonwebtoken::Algorithm;
use keycloak_auth::VerifyError;
use serde_json::json;
use uuid::Uuid;

use crate::support::{keycloak, now, sign, sign_with, start_fake};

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
