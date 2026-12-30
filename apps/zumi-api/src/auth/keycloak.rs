use secrecy::{ExposeSecret, SecretString};
use serde::Deserialize;

use super::error::KeycloakError;

#[derive(Deserialize)]
pub(crate) struct Tokens {
    pub(crate) access_token: String,
    pub(crate) expires_in: u64,
    pub(crate) refresh_token: Option<String>,
    #[serde(default)]
    pub(crate) scope: String,
}

#[derive(Deserialize)]
struct Refusal {
    error: String,
}

pub(crate) struct Broker {
    pub(crate) http: reqwest::Client,
    pub(crate) endpoint: String,
    pub(crate) client_id: String,
    pub(crate) client_secret: SecretString,
}

impl Broker {
    async fn post(
        &self,
        path: &str,
        form: &[(&str, &str)],
    ) -> Result<reqwest::Response, KeycloakError> {
        let credentials = [
            ("client_id", self.client_id.as_str()),
            ("client_secret", self.client_secret.expose_secret()),
        ];

        let response = self
            .http
            .post(format!("{}/{path}", self.endpoint))
            .form(&[&credentials[..], form].concat())
            .send()
            .await?;

        let status = response.status();

        if status.is_success() {
            return Ok(response);
        }

        let error = response
            .json::<Refusal>()
            .await
            .map_or_else(|_| String::new(), |refusal| refusal.error);

        Err(KeycloakError::Refused { status, error })
    }

    pub(crate) async fn tokens(&self, form: &[(&str, &str)]) -> Result<Tokens, KeycloakError> {
        Ok(self.post("token", form).await?.json().await?)
    }

    pub(crate) async fn refresh(
        &self,
        offline_token: &str,
        scope: &str,
    ) -> Result<Tokens, KeycloakError> {
        self.tokens(&[
            ("grant_type", "refresh_token"),
            ("refresh_token", offline_token),
            ("scope", scope),
        ])
        .await
    }

    pub(crate) async fn revoke(&self, offline_token: &str) -> Result<(), KeycloakError> {
        self.post(
            "revoke",
            &[
                ("token", offline_token),
                ("token_type_hint", "refresh_token"),
            ],
        )
        .await?;

        Ok(())
    }
}
