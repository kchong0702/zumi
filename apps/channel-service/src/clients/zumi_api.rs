mod error;

use std::{sync::Arc, time::Duration};

use keycloak_auth::Keycloak;
use reqwest::{RequestBuilder, Response};
use telemetry::trace_headers;
use uuid::Uuid;

use crate::{
    config,
    domain::{Settings, ToolName},
};

pub(crate) use error::Error;

pub(crate) struct ZumiApi {
    http: reqwest::Client,
    url: String,
    keycloak: Arc<Keycloak>,
    timeout: Duration,
}

impl ZumiApi {
    pub(crate) fn new(
        http: reqwest::Client,
        keycloak: Arc<Keycloak>,
        config: &config::ZumiApiServer,
    ) -> Self {
        Self {
            http,
            url: config.url.as_str().trim_end_matches('/').to_owned(),
            keycloak,
            timeout: config.timeout,
        }
    }

    async fn send(&self, request: RequestBuilder) -> Result<Response, Error> {
        let token = self.keycloak.client_token().await?;

        let response = request
            .bearer_auth(token.as_str())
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
