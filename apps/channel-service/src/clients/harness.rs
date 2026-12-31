mod error;

use std::time::Duration;

use futures_util::StreamExt;
use keycloak_auth::AccessToken;
use reqwest::{RequestBuilder, Response};
use serde::Deserialize;
use serde_json::{Value, json};
use sse_stream::SseStream;
use uuid::Uuid;

use crate::{
    config,
    domain::{
        self, AgentRun, ApprovalDecision, EventId, HarnessEvent, Input, PlanDecision, RunAction,
        Settings,
    },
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

fn resume(interrupt_id: &str, payload: &Value) -> Value {
    json!([{ "interruptId": interrupt_id, "status": "resolved", "payload": payload }])
}

pub(crate) struct Harness {
    http: reqwest::Client,
    url: String,
    audience: String,
    max_event_bytes: usize,
    cancel_timeout: Duration,
}

impl Harness {
    pub(crate) fn new(http: reqwest::Client, config: &config::HarnessServer) -> Self {
        Self {
            http,
            url: config.url.as_str().trim_end_matches('/').to_owned(),
            audience: config.audience.clone(),
            max_event_bytes: config.max_event_bytes.get(),
            cancel_timeout: config.cancel_timeout,
        }
    }

    pub(crate) fn audience(&self) -> &str {
        &self.audience
    }

    pub(crate) fn cancel_timeout(&self) -> Duration {
        self.cancel_timeout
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
        thread_id: Uuid,
        input: &Input,
        settings: &Settings,
    ) -> Result<Events, Error> {
        let mut body = json!({
            "threadId": thread_id,
            "runId": run.id,
            "messages": [],
            "state": {},
            "tools": [],
            "context": [],
            "forwardedProps": {},
        });

        match input {
            Input::Message {
                mode,
                open_note,
                timezone,
                approval,
                content,
            } => {
                body["messages"] = json!([{ "id": run.id, "role": "user", "content": content }]);

                body["forwardedProps"] = json!({
                    "mode": mode,
                    "open_note": open_note,
                    "timezone": timezone,
                    "approval": approval,
                });
            }
            Input::PlanDecision {
                interrupt_id,
                decision,
            } => {
                let payload = match decision {
                    PlanDecision::Start => json!({ "type": "approve" }),
                    PlanDecision::Edit { change } => {
                        json!({ "type": "respond", "message": change })
                    }
                    PlanDecision::Discard => json!({ "type": "reject" }),
                };

                body["resume"] = resume(interrupt_id, &payload);
            }
            Input::ApprovalDecision {
                interrupt_id,
                decision,
            } => {
                let payload = match decision {
                    ApprovalDecision::Allow => json!({ "type": "approve" }),
                    ApprovalDecision::AlwaysAllow { .. } => {
                        json!({ "type": "approve", "always": true })
                    }
                    ApprovalDecision::Edit { args } => json!({ "type": "edit", "args": args }),
                    ApprovalDecision::Deny => json!({ "type": "reject" }),
                };

                body["resume"] = resume(interrupt_id, &payload);
            }
        }

        if let (Value::Object(props), Value::Object(settings)) =
            (&mut body["forwardedProps"], json!(settings))
        {
            props.extend(settings);
        }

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

    pub(crate) async fn act(
        &self,
        token: &AccessToken,
        run: &AgentRun,
        action: &RunAction,
    ) -> Result<(), Error> {
        let url = format!("{}/runs/{}", self.url, run.id);

        let request = match action {
            RunAction::Cancel => self.http.post(format!("{url}/cancel")),
            RunAction::Edit(content) => self
                .http
                .put(format!("{url}/message"))
                .json(&json!({ "id": run.id, "role": "user", "content": content })),
            RunAction::Delete => self.http.delete(url),
            RunAction::SendNow => self.http.post(format!("{url}/send-now")),
        };

        send(request.bearer_auth(token.as_str())).await?;

        Ok(())
    }
}
