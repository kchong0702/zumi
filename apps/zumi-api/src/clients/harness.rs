mod error;

use std::{sync::Arc, time::Duration};

use axum::http::{StatusCode, header::RETRY_AFTER};
use keycloak_auth::{Keycloak, User};
use reqwest::Method;
use serde::{Serialize, de::DeserializeOwned};
use serde_json::{Value, json};
use telemetry::trace_headers;
use uuid::Uuid;

use crate::{
    config,
    domain::{NewThread, Settings, Thread},
};

pub(crate) use error::Error;

pub(crate) struct Harness {
    keycloak: Arc<Keycloak>,
    http: reqwest::Client,
    url: String,
    audience: String,
    answer_timeout: Duration,
    run_timeout: Duration,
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
            run_timeout: config.run_timeout,
        }
    }

    pub(crate) fn request(&self, method: Method, path: &str) -> reqwest::RequestBuilder {
        self.http.request(method, format!("{}/{path}", self.url))
    }

    pub(crate) fn answer_timeout(&self) -> Duration {
        self.answer_timeout
    }

    pub(crate) fn run_timeout(&self) -> Duration {
        self.run_timeout
    }

    pub(crate) async fn response(
        &self,
        user: &User,
        request: reqwest::RequestBuilder,
    ) -> Result<reqwest::Response, Error> {
        let token = self.keycloak.exchange(user, &self.audience).await?;

        let response = request
            .bearer_auth(token.as_str())
            .headers(trace_headers())
            .send()
            .await?;

        match response.status() {
            status if status.is_success() => Ok(response),
            StatusCode::NOT_FOUND => Err(Error::NotFound),
            StatusCode::UNPROCESSABLE_ENTITY => Err(Error::Invalid),
            StatusCode::TOO_MANY_REQUESTS => {
                Err(Error::Busy(response.headers().get(RETRY_AFTER).cloned()))
            }
            status => Err(Error::Refused(status)),
        }
    }

    pub(crate) async fn send<T: DeserializeOwned>(
        &self,
        user: &User,
        request: reqwest::RequestBuilder,
    ) -> Result<T, Error> {
        Ok(self.response(user, request).await?.json().await?)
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

    pub(crate) async fn start_run(
        &self,
        user: &User,
        thread: &NewThread,
        run_id: Uuid,
        message: &str,
        settings: &Settings,
        mut forwarded_props: Value,
    ) -> Result<(), Error> {
        let request = self.request(Method::POST, "threads").json(thread);
        let thread: Thread = self.send(user, request).await?;

        if let (Some(props), Value::Object(settings)) =
            (forwarded_props.as_object_mut(), json!(settings))
        {
            props.extend(settings);
        }

        let request = self.request(Method::POST, "runs").json(&json!({
            "threadId": thread.id,
            "runId": run_id,
            "messages": [{ "id": run_id, "role": "user", "content": message }],
            "state": {},
            "tools": [],
            "context": [],
            "forwardedProps": forwarded_props,
        }));

        self.response(user, request).await?;

        Ok(())
    }
}
