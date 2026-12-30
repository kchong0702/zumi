mod error;

use std::{sync::Arc, time::Duration};

use axum::http::StatusCode;
use keycloak_auth::{Keycloak, User};
use reqwest::Method;
use serde::{Serialize, de::DeserializeOwned};

use crate::config;

pub(crate) use error::Error;

pub(crate) struct Harness {
    keycloak: Arc<Keycloak>,
    http: reqwest::Client,
    url: String,
    audience: String,
    answer_timeout: Duration,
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
            answer_timeout: config.answer_timeout,
        }
    }

    pub(crate) fn request(&self, method: Method, path: &str) -> reqwest::RequestBuilder {
        self.http.request(method, format!("{}/{path}", self.url))
    }

    pub(crate) fn answer_timeout(&self) -> Duration {
        self.answer_timeout
    }

    pub(crate) async fn send<T: DeserializeOwned>(
        &self,
        user: &User,
        request: reqwest::RequestBuilder,
    ) -> Result<T, Error> {
        let token = self.keycloak.exchange(user, &self.audience).await?;
        let response = request.bearer_auth(token.as_str()).send().await?;

        match response.status() {
            status if status.is_success() => Ok(response.json().await?),
            StatusCode::NOT_FOUND => Err(Error::NotFound),
            StatusCode::UNPROCESSABLE_ENTITY => Err(Error::Invalid),
            status => Err(Error::Refused(status)),
        }
    }

    pub(crate) async fn get<T: DeserializeOwned>(
        &self,
        user: &User,
        path: &str,
        query: &impl Serialize,
    ) -> Result<T, Error> {
        let request = self.request(Method::GET, path).query(query);

        self.send(user, request).await
    }
}
