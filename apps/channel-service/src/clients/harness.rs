mod error;

use futures_util::StreamExt;
use keycloak_auth::AccessToken;
use reqwest::{RequestBuilder, Response};
use serde::Deserialize;
use serde_json::json;
use sse_stream::SseStream;

use crate::{
    config,
    domain::{self, AgentRun, EventId, HarnessEvent},
};

pub(crate) use error::Error;

pub(crate) struct Events {
    sse: SseStream<reqwest::Body>,
    max_event_bytes: usize,
}

impl Events {
    pub(crate) async fn next(&mut self) -> Option<Result<HarnessEvent, Error>> {
        loop {
            match self.sse.next().await? {
                Err(error) => return Some(Err(error.into())),
                Ok(block) => {
                    if let Some(data) = block.data {
                        return Some(
                            domain::parse(block.id, data, self.max_event_bytes)
                                .map_err(|error| Error::Malformed(error.0)),
                        );
                    }
                }
            }
        }
    }
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Detail {
    Text(String),
    Coded {
        code: Option<String>,
        message: String,
    },
}

#[derive(Deserialize)]
struct Refusal {
    detail: Detail,
}

async fn send(request: RequestBuilder) -> Result<Response, Error> {
    let response = request.send().await?;
    let status = response.status();

    if status.is_success() {
        return Ok(response);
    }

    let (code, message) = match serde_json::from_slice::<Refusal>(&response.bytes().await?) {
        Ok(Refusal {
            detail: Detail::Text(message),
        }) => (None, message),
        Ok(Refusal {
            detail: Detail::Coded { code, message },
        }) => (code, message),
        Err(_) => (None, String::new()),
    };

    let message = if message.is_empty() {
        status.canonical_reason().unwrap_or_default().to_owned()
    } else {
        message
    };

    Err(Error::Refused {
        status,
        code,
        message,
    })
}

pub(crate) struct Harness {
    http: reqwest::Client,
    url: String,
    max_event_bytes: usize,
}

impl Harness {
    pub(crate) fn new(http: reqwest::Client, config: &config::HarnessServer) -> Self {
        Self {
            http,
            url: config.url.as_str().trim_end_matches('/').to_owned(),
            max_event_bytes: config.max_event_bytes.get(),
        }
    }

    fn events_of(&self, response: Response) -> Events {
        Events {
            sse: SseStream::new(response.into()),
            max_event_bytes: self.max_event_bytes,
        }
    }

    pub(crate) async fn post_run(
        &self,
        token: &AccessToken,
        run: &AgentRun,
        text: &str,
    ) -> Result<Events, Error> {
        let body = json!({
            "threadId": run.user_id,
            "runId": run.id,
            "messages": [{ "id": run.id, "role": "user", "content": text }],
            "state": {},
            "tools": [],
            "context": [],
            "forwardedProps": {},
        });

        let request = self
            .http
            .post(format!("{}/runs", self.url))
            .bearer_auth(token.as_str())
            .json(&body);

        Ok(self.events_of(send(request).await?))
    }

    pub(crate) async fn events(
        &self,
        token: &AccessToken,
        run: &AgentRun,
        after: EventId,
    ) -> Result<Events, Error> {
        let request = self
            .http
            .get(format!("{}/runs/{}/events", self.url, run.id))
            .bearer_auth(token.as_str())
            .header("Last-Event-ID", i64::from(after));

        Ok(self.events_of(send(request).await?))
    }

    pub(crate) async fn cancel(&self, token: &AccessToken, run: &AgentRun) -> Result<(), Error> {
        let request = self
            .http
            .post(format!("{}/runs/{}/cancel", self.url, run.id))
            .bearer_auth(token.as_str());

        send(request).await?;

        Ok(())
    }
}
