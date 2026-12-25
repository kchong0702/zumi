mod error;

use futures_util::StreamExt;
use keycloak_auth::AccessToken;
use reqwest::{RequestBuilder, Response};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json, value::RawValue};
use sse_stream::SseStream;
use telemetry::trace_headers;
use uuid::Uuid;

use crate::{
    config,
    runs::{Run, RunStatus},
};

pub(crate) use error::{Error, NegativeEventId};

#[derive(Clone, Copy, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Mode {
    #[default]
    Normal,
    Research,
    DeepResearch,
}

#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub(crate) enum PlanDecision {
    Start,
    Edit { change: String },
    Discard,
}

#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub(crate) enum ApprovalDecision {
    Allow,
    AlwaysAllow,
    Edit { args: Map<String, Value> },
    Deny,
    Choose { choice: String },
}

pub(crate) enum Input {
    Message {
        mode: Mode,
        open_note: Option<String>,
        timezone: Option<String>,
        approval: Option<String>,
        text: String,
    },
    PlanDecision {
        interrupt_id: String,
        decision: PlanDecision,
    },
    ApprovalDecision {
        interrupt_id: String,
        decision: ApprovalDecision,
    },
}

pub(crate) enum RunAction {
    Cancel,
    Edit(String),
    Delete,
    SendNow,
}

#[derive(
    Debug, Clone, Copy, Default, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize, sqlx::Type,
)]
#[serde(try_from = "i64")]
#[sqlx(transparent)]
pub(crate) struct EventId(i64);

impl TryFrom<i64> for EventId {
    type Error = NegativeEventId;

    fn try_from(id: i64) -> Result<Self, Self::Error> {
        if id < 0 {
            Err(NegativeEventId)
        } else {
            Ok(Self(id))
        }
    }
}

pub(crate) struct HarnessEvent {
    pub(crate) id: EventId,
    pub(crate) end: Option<RunStatus>,
    pub(crate) data: Box<RawValue>,
}

#[derive(Deserialize)]
struct Outcome {
    #[serde(rename = "type", default)]
    kind: String,
}

#[derive(Deserialize)]
struct Head {
    #[serde(rename = "type", default)]
    kind: String,
    outcome: Option<Outcome>,
}

fn parse(id: Option<String>, data: String, max_event_bytes: usize) -> Result<HarnessEvent, Error> {
    if data.len() > max_event_bytes {
        return Err(Error::Malformed("an event is larger than max_event_bytes"));
    }

    let id = id
        .ok_or(Error::Malformed("an event has no id of its own"))?
        .parse::<i64>()
        .ok()
        .and_then(|id| EventId::try_from(id).ok())
        .ok_or(Error::Malformed("an event id is not a number"))?;

    let head: Head =
        serde_json::from_str(&data).map_err(|_| Error::Malformed("an event is not JSON"))?;

    let end = match head.kind.as_str() {
        "RUN_FINISHED"
            if head
                .outcome
                .is_some_and(|outcome| outcome.kind == "cancelled") =>
        {
            Some(RunStatus::Cancelled)
        }
        "RUN_FINISHED" => Some(RunStatus::Finished),
        "RUN_ERROR" => Some(RunStatus::Error),
        _ => None,
    };

    let data = RawValue::from_string(data).map_err(|_| Error::Malformed("an event is not JSON"))?;

    Ok(HarnessEvent { id, end, data })
}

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
                        return Some(parse(block.id, data, self.max_event_bytes));
                    }
                }
            }
        }
    }
}

#[derive(Deserialize)]
struct Detail {
    message: String,
}

#[derive(Deserialize)]
struct Refusal {
    detail: Detail,
}

async fn send(request: RequestBuilder) -> Result<Response, Error> {
    let response = request.headers(trace_headers()).send().await?;
    let status = response.status();

    if status.is_success() {
        return Ok(response);
    }

    let message = serde_json::from_slice::<Refusal>(&response.bytes().await?)
        .ok()
        .map(|refusal| refusal.detail.message)
        .filter(|message| !message.is_empty())
        .unwrap_or_else(|| status.canonical_reason().unwrap_or_default().to_owned());

    Err(Error::Refused { status, message })
}

fn resume(interrupt_id: &str, payload: &Value) -> Value {
    json!([{ "interruptId": interrupt_id, "status": "resolved", "payload": payload }])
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
        run: &Run,
        thread_id: Uuid,
        input: &Input,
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
                text,
            } => {
                body["messages"] = json!([{ "id": run.id, "role": "user", "content": text }]);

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
                    ApprovalDecision::AlwaysAllow => json!({ "type": "approve", "always": true }),
                    ApprovalDecision::Edit { args } => json!({ "type": "edit", "args": args }),
                    ApprovalDecision::Deny => json!({ "type": "reject" }),
                    ApprovalDecision::Choose { choice } => {
                        json!({ "type": "choose", "choice": choice })
                    }
                };

                body["resume"] = resume(interrupt_id, &payload);
            }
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
        run: &Run,
        after: EventId,
    ) -> Result<Events, Error> {
        let request = self
            .http
            .get(format!("{}/runs/{}/events", self.url, run.id))
            .bearer_auth(token.as_str())
            .header("Last-Event-ID", after.0);

        Ok(self.events_of(send(request).await?))
    }

    pub(crate) async fn act(
        &self,
        token: &AccessToken,
        run: &Run,
        action: &RunAction,
    ) -> Result<(), Error> {
        let url = format!("{}/runs/{}", self.url, run.id);

        let request = match action {
            RunAction::Cancel => self.http.post(format!("{url}/cancel")),
            RunAction::Edit(text) => self
                .http
                .put(format!("{url}/message"))
                .json(&json!({ "id": run.id, "role": "user", "content": text })),
            RunAction::Delete => self.http.delete(url),
            RunAction::SendNow => self.http.post(format!("{url}/send-now")),
        };

        send(request.bearer_auth(token.as_str())).await?;

        Ok(())
    }
}
