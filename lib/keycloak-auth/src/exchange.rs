pub mod error;

use serde::Deserialize;

use crate::{AccessToken, ExchangeError, Keycloak, User};

const TOKEN_EXCHANGE: &str = "urn:ietf:params:oauth:grant-type:token-exchange";
const ACCESS_TOKEN_TYPE: &str = "urn:ietf:params:oauth:token-type:access_token";

#[derive(Deserialize)]
struct TokenResponse {
    access_token: String,
}

impl Keycloak {
    pub async fn exchange(
        &self,
        user: &User,
        audience: &str,
    ) -> Result<AccessToken, ExchangeError> {
        let response = self
            .http
            .post(&self.token_endpoint)
            .form(&[
                ("client_id", self.client_id.as_str()),
                ("client_secret", self.client_secret.as_str()),
                ("grant_type", TOKEN_EXCHANGE),
                ("subject_token", user.token.as_str()),
                ("subject_token_type", ACCESS_TOKEN_TYPE),
                ("audience", audience),
            ])
            .send()
            .await?;
        let status = response.status();
        if !status.is_success() {
            return Err(ExchangeError::Refused {
                status,
                body: response.text().await?,
            });
        }
        let TokenResponse { access_token } = response.json().await?;
        Ok(AccessToken(access_token))
    }
}
