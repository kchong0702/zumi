use keycloak_auth::VerifyError;
use serde_json::json;

use crate::common::{keycloak, sign, start_fake};

#[tokio::test]
async fn with_audience_accepts_only_tokens_for_that_audience() {
    let keycloak = keycloak(&start_fake(None).await);
    let mcp = keycloak.with_audience("zumi-mcp").unwrap();
    let mcp_token = sign(|claims| claims["aud"] = json!("zumi-mcp"));

    assert!(mcp.verify(&mcp_token).await.is_ok());
    assert!(matches!(
        mcp.verify(&sign(|_| {})).await,
        Err(VerifyError::InvalidToken(_))
    ));
    assert!(matches!(
        keycloak.verify(&mcp_token).await,
        Err(VerifyError::InvalidToken(_))
    ));
}
