pub mod error;
mod extractor;
pub mod user;

use serde_json::Value;
use uuid::Uuid;

use crate::{AccessToken, Keycloak, User, VerifyError};

impl Keycloak {
    pub async fn verify(&self, token: &str) -> Result<User, VerifyError> {
        let (_, claims) = self.layer.validate_raw_token(token).await?;
        if claims.extra.get("client_id").is_some() {
            return Err(VerifyError::NotAUser);
        }

        let id = Uuid::parse_str(&claims.subject).map_err(|_| VerifyError::NotAUser)?;
        let scopes = claims
            .extra
            .get("scope")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .split_whitespace()
            .map(str::to_owned)
            .collect();
        Ok(User {
            id,
            token: AccessToken(token.to_owned()),
            expires_at: claims.expires_at,
            scopes,
        })
    }

    pub async fn verify_client(&self, token: &str) -> Result<String, VerifyError> {
        let (_, claims) = self.layer.validate_raw_token(token).await?;
        claims
            .extra
            .get("client_id")
            .and_then(Value::as_str)
            .map(str::to_owned)
            .ok_or(VerifyError::NotAClient)
    }
}
