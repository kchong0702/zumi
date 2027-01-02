mod error;

use std::sync::Arc;

use axum::http::StatusCode;
use keycloak_auth::{Keycloak, User};
use serde::{Serialize, de::DeserializeOwned};

use crate::config;

pub(crate) use error::Error;

pub(crate) struct Harness {
    keycloak: Arc<Keycloak>,
    http: reqwest::Client,
    url: String,
    audience: String,
}

impl Harness {
    pub(crate) fn new(
        keycloak: Arc<Keycloak>,
        http: reqwest::Client,
        config: config::HarnessServer,
    ) -> Self {
        Self {
            keycloak,
            http,
            url: config.url.as_str().trim_end_matches('/').to_owned(),
            audience: config.audience,
        }
    }

    pub(crate) async fn get<T: DeserializeOwned>(
        &self,
        user: &User,
        path: &str,
        query: &impl Serialize,
    ) -> Result<T, Error> {
        let token = self.keycloak.exchange(user, &self.audience).await?;

        let response = self
            .http
            .get(format!("{}/{path}", self.url))
            .bearer_auth(token.as_str())
            .query(query)
            .send()
            .await?;

        match response.status() {
            status if status.is_success() => Ok(response.json().await?),
            StatusCode::NOT_FOUND => Err(Error::NotFound),
            StatusCode::UNPROCESSABLE_ENTITY => Err(Error::Invalid),
            status => Err(Error::Refused(status)),
        }
    }
}
