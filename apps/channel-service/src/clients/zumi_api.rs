mod error;

use std::time::Duration;

use reqwest::{RequestBuilder, Response};
use secrecy::{ExposeSecret, SecretString};
use serde::Deserialize;
use telemetry::trace_headers;
use uuid::Uuid;

use crate::{
    config,
    domain::{Settings, ToolName},
};

pub(crate) use error::Error;

#[derive(Deserialize)]
struct ClientToken {
    access_token: String,
}

pub(crate) struct ZumiApi {
    http: reqwest::Client,
    url: String,
    token_url: String,
    client_id: String,
    client_secret: SecretString,
    timeout: Duration,
}

impl ZumiApi {
    pub(crate) fn new(
        http: reqwest::Client,
        auth: &keycloak_auth::Config,
        config: &config::ZumiApiServer,
    ) -> Self {
        Self {
            http,
            url: config.url.as_str().trim_end_matches('/').to_owned(),
            token_url: format!(
                "{}/realms/{}/protocol/openid-connect/token",
                auth.url.as_str().trim_end_matches('/'),
                auth.realm
            ),
            client_id: auth.client_id.clone(),
            client_secret: auth.client_secret.clone(),
            timeout: config.timeout,
        }
    }

    async fn token(&self) -> Result<String, Error> {
        let response = self
            .http
            .post(&self.token_url)
            .timeout(self.timeout)
            .form(&[
                ("client_id", self.client_id.as_str()),
                ("client_secret", self.client_secret.expose_secret()),
                ("grant_type", "client_credentials"),
            ])
            .send()
            .await?;

        let status = response.status();

        if !status.is_success() {
            return Err(Error::Keycloak(status));
        }

        Ok(response.json::<ClientToken>().await?.access_token)
    }

    async fn send(&self, request: RequestBuilder) -> Result<Response, Error> {
        let token = self.token().await?;

        let response = request
            .bearer_auth(token)
            .headers(trace_headers())
            .timeout(self.timeout)
            .send()
            .await?;

        let status = response.status();

        if status.is_success() {
            Ok(response)
        } else {
            Err(Error::Refused(status))
        }
    }

    pub(crate) async fn settings(&self, user_id: Uuid) -> Result<Settings, Error> {
        let request = self
            .http
            .get(format!("{}/api/users/{user_id}/settings", self.url));

        Ok(self.send(request).await?.json().await?)
    }

    pub(crate) async fn always_allow(&self, user_id: Uuid, tool: &ToolName) -> Result<(), Error> {
        let request = self.http.put(format!(
            "{}/api/users/{user_id}/always-allowed/{tool}",
            self.url
        ));

        self.send(request).await?;

        Ok(())
    }
}
