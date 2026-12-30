use std::time::Duration;

use async_trait::async_trait;
use base64::{Engine, prelude::BASE64_URL_SAFE_NO_PAD};
use reqwest::Url;
use secrecy::ExposeSecret;
use serde::Deserialize;

use super::{
    domain::{Authorization, Consent, Grant, Linked, Provider},
    error::ProviderError,
};
use crate::config;

const IDENTITY: &str = "openid email";

#[derive(Deserialize)]
struct Tokens {
    access_token: String,
    expires_in: Option<u64>,
    refresh_token: Option<String>,
    #[serde(default)]
    scope: String,
    id_token: Option<String>,
}

impl From<Tokens> for Grant {
    fn from(tokens: Tokens) -> Self {
        Self {
            access_token: tokens.access_token,
            refresh_token: tokens.refresh_token,
            expires_in: tokens.expires_in.map(Duration::from_secs),
        }
    }
}

#[derive(Deserialize)]
struct Identity {
    email: String,
}

#[derive(Deserialize)]
struct Refusal {
    error: String,
}

pub(super) struct Google {
    http: reqwest::Client,
    config: config::OAuthClient,
}

impl Google {
    pub(super) fn new(http: reqwest::Client, config: config::OAuthClient) -> Self {
        Self { http, config }
    }

    async fn post(
        &self,
        url: &Url,
        form: &[(&str, &str)],
    ) -> Result<reqwest::Response, ProviderError> {
        let response = self.http.post(url.clone()).form(form).send().await?;
        let status = response.status();

        if status.is_success() {
            return Ok(response);
        }

        let error = response
            .json::<Refusal>()
            .await
            .map_or_else(|_| status.to_string(), |refusal| refusal.error);

        Err(if error == "invalid_grant" {
            ProviderError::Refused
        } else {
            ProviderError::Failed(error)
        })
    }

    async fn tokens(&self, form: &[(&str, &str)]) -> Result<Tokens, ProviderError> {
        let client = [
            ("client_id", self.config.client_id.as_str()),
            ("client_secret", self.config.client_secret.expose_secret()),
        ];

        Ok(self
            .post(&self.config.token_url, &[&client[..], form].concat())
            .await?
            .json()
            .await?)
    }
}

#[async_trait]
impl Provider for Google {
    fn id(&self) -> &'static str {
        "google"
    }

    fn name(&self) -> &'static str {
        "Google"
    }

    fn is_set_up(&self) -> bool {
        !self.config.client_id.is_empty() && !self.config.client_secret.expose_secret().is_empty()
    }

    fn consent_url(&self, scopes: &[String], consent: &Consent) -> Url {
        let mut url = self.config.authorize_url.clone();

        url.query_pairs_mut()
            .append_pair("response_type", "code")
            .append_pair("client_id", &self.config.client_id)
            .append_pair("redirect_uri", &consent.redirect_uri)
            .append_pair("scope", &format!("{IDENTITY} {}", scopes.join(" ")))
            .append_pair("state", &consent.state)
            .append_pair("code_challenge", &consent.code_challenge)
            .append_pair("code_challenge_method", "S256")
            .append_pair("access_type", "offline")
            .append_pair("prompt", "consent");

        url
    }

    async fn redeem(&self, authorization: &Authorization) -> Result<Linked, ProviderError> {
        let tokens = self
            .tokens(&[
                ("grant_type", "authorization_code"),
                ("code", &authorization.code),
                ("code_verifier", &authorization.code_verifier),
                ("redirect_uri", &authorization.redirect_uri),
            ])
            .await?;

        let account = tokens
            .id_token
            .as_deref()
            .and_then(|token| token.split('.').nth(1))
            .and_then(|claims| BASE64_URL_SAFE_NO_PAD.decode(claims).ok())
            .and_then(|claims| serde_json::from_slice::<Identity>(&claims).ok())
            .map(|identity| identity.email)
            .ok_or_else(|| ProviderError::Failed("the answer names no account".to_owned()))?;

        Ok(Linked {
            account,
            scopes: tokens.scope.split_whitespace().map(str::to_owned).collect(),
            grant: tokens.into(),
        })
    }

    async fn refresh(&self, refresh_token: &str) -> Result<Grant, ProviderError> {
        Ok(self
            .tokens(&[
                ("grant_type", "refresh_token"),
                ("refresh_token", refresh_token),
            ])
            .await?
            .into())
    }

    async fn revoke(&self, token: &str) -> Result<(), ProviderError> {
        self.post(&self.config.revoke_url, &[("token", token)])
            .await?;

        Ok(())
    }

    fn revokes_the_account(&self) -> bool {
        true
    }
}
