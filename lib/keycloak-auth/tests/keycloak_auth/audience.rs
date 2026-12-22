use keycloak_auth::VerifyError;
use serde_json::json;

use crate::support::{keycloak, sign, start_fake};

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
