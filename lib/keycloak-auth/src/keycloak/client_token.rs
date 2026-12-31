use std::{
    sync::PoisonError,
    time::{Duration, Instant},
};

use secrecy::ExposeSecret;
use serde::Deserialize;

use crate::{AccessToken, ClientTokenError, Keycloak};

const RENEW_BEFORE: Duration = Duration::from_secs(30);

#[derive(Deserialize)]
struct TokenResponse {
    access_token: String,
    expires_in: u64,
}

pub(crate) struct CachedToken {
    token: AccessToken,
    renew_at: Instant,
}

impl Keycloak {
    pub async fn client_token(&self) -> Result<AccessToken, ClientTokenError> {
        let cached = self
            .client_token
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .as_ref()
            .filter(|cached| Instant::now() < cached.renew_at)
            .map(|cached| cached.token.clone());

        if let Some(token) = cached {
            return Ok(token);
        }

        let requested_at = Instant::now();

        let response = self
            .http
            .post(&self.token_endpoint)
            .form(&[
                ("client_id", self.client_id.as_str()),
                ("client_secret", self.client_secret.expose_secret()),
                ("grant_type", "client_credentials"),
            ])
            .send()
            .await?;

        let status = response.status();

        if !status.is_success() {
            let body = response.text().await?;

            return Err(ClientTokenError::Refused { status, body });
        }

        let TokenResponse {
            access_token,
            expires_in,
        } = response.json().await?;

        let token = AccessToken(access_token.into());

        *self
            .client_token
            .lock()
            .unwrap_or_else(PoisonError::into_inner) = Some(CachedToken {
            token: token.clone(),
            renew_at: requested_at + Duration::from_secs(expires_in).saturating_sub(RENEW_BEFORE),
        });

        Ok(token)
    }
}
