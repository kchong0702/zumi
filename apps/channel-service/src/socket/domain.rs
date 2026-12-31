use axum::{
    extract::ws::Utf8Bytes,
    http::{
        HeaderMap,
        header::{HOST, ORIGIN},
    },
};
use serde::{Deserialize, Serialize};
use serde_json::value::RawValue;
use time::OffsetDateTime;
use tokio::time::Instant;
use uuid::Uuid;

use crate::domain::{AgentRunId, ApprovalDecision, Content, EventId, Mode, PlanDecision};

#[derive(Debug, Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum ErrorCode {
    BadRequest,
    Unauthorized,
    NotFound,
    RunInProgress,
    DailyLimitReached,
    ResearchOff,
    NotQueued,
    RunEnded,
    HarnessError,
    Internal,
}

impl ErrorCode {
    pub(crate) fn message(self) -> &'static str {
        match self {
            Self::BadRequest => "The harness refused the request as invalid.",
            Self::Unauthorized => "The app's token was refused. Sign in again.",
            Self::NotFound => "There is no such run.",
            Self::RunInProgress => "Another run is still going.",
            Self::DailyLimitReached => "You've reached your daily limit.",
            Self::ResearchOff => "Research is switched off.",
            Self::NotQueued => "This message has left the queue, so it can't be changed.",
            Self::RunEnded => "This run has ended. Send a new message with a new id.",
            Self::HarnessError => "The assistant could not take the request. Try again.",
            Self::Internal => "Something went wrong in the channel service. Try again.",
        }
    }
}

#[derive(Deserialize)]
struct Tagged {
    #[serde(rename = "type", default)]
    kind: String,
}

#[derive(Deserialize)]
#[serde(
    tag = "type",
    rename_all = "snake_case",
    rename_all_fields = "camelCase"
)]
pub(crate) enum ClientMessage {
    Auth {
        #[serde(default)]
        token: String,
    },
    Message {
        id: AgentRunId,
        thread_id: Uuid,
        #[serde(default)]
        mode: Mode,
        open_note: Option<String>,
        timezone: Option<String>,
        interrupt_id: Option<String>,
        content: Content,
    },
    DecidePlan {
        id: AgentRunId,
        thread_id: Uuid,
        interrupt_id: String,
        decision: PlanDecision,
    },
    DecideApproval {
        id: AgentRunId,
        thread_id: Uuid,
        interrupt_id: String,
        decision: ApprovalDecision,
    },
    Resume {
        run_id: AgentRunId,
        #[serde(default)]
        last_event_id: EventId,
    },
    Cancel {
        run_id: AgentRunId,
    },
    Edit {
        run_id: AgentRunId,
        content: Content,
    },
    Delete {
        run_id: AgentRunId,
    },
    SendNow {
        run_id: AgentRunId,
    },
}

impl ClientMessage {
    pub(crate) fn parse(data: &[u8]) -> Result<Self, String> {
        serde_json::from_slice(data).map_err(|_| match serde_json::from_slice::<Tagged>(data) {
            Err(_) => "A message must be a JSON object.".to_owned(),
            Ok(tagged) => match tagged.kind.as_str() {
                "auth" => "auth needs a token.".to_owned(),
                "message" => "message needs a UUID id and threadId, a known mode, and content: \
                    text parts that aren't empty and image or document parts, each a zumi file \
                    with its SHA-256 as value, a mimeType and a filename."
                    .to_owned(),
                "decide_plan" => "decide_plan needs a UUID id and threadId, an \
                    interruptId and a decision: start, edit with a change, or discard."
                    .to_owned(),
                "decide_approval" => "decide_approval needs a UUID id and threadId, an \
                    interruptId and a decision: allow, always_allow with its tool, edit with args, \
                    deny, or choose with a choice."
                    .to_owned(),
                "resume" => "resume needs a runId and a lastEventId of 0 or more.".to_owned(),
                "edit" => "edit needs a runId and content: text parts that aren't empty and \
                    image or document parts, each a zumi file with its SHA-256 as value, a \
                    mimeType and a filename."
                    .to_owned(),
                "cancel" | "delete" | "send_now" => {
                    format!("{} needs a runId.", tagged.kind)
                }
                other => format!("Unknown message type {other:?}."),
            },
        })
    }
}

#[derive(Serialize)]
#[serde(
    tag = "state",
    rename_all = "snake_case",
    rename_all_fields = "camelCase"
)]
pub(crate) enum StreamState {
    Reconnecting {
        attempt: u32,
        #[serde(with = "time::serde::rfc3339")]
        retry_at: OffsetDateTime,
    },
    Reconnected,
}

#[derive(Serialize)]
#[serde(
    tag = "type",
    rename_all = "snake_case",
    rename_all_fields = "camelCase"
)]
pub(crate) enum ServerMessage {
    Ready,
    Event {
        run_id: AgentRunId,
        #[serde(skip_serializing_if = "Option::is_none")]
        event_id: Option<EventId>,
        event: Box<RawValue>,
    },
    Status {
        run_id: AgentRunId,
        #[serde(flatten)]
        state: StreamState,
    },
    Error {
        #[serde(skip_serializing_if = "Option::is_none")]
        run_id: Option<AgentRunId>,
        code: ErrorCode,
        message: String,
    },
}

impl ServerMessage {
    pub(crate) fn error(run_id: Option<AgentRunId>, code: ErrorCode) -> Self {
        Self::Error {
            run_id,
            code,
            message: code.message().to_owned(),
        }
    }

    pub(crate) fn text(&self) -> Option<Utf8Bytes> {
        serde_json::to_string(self)
            .inspect_err(|error| tracing::error!(%error, "could not encode a message"))
            .ok()
            .map(Utf8Bytes::from)
    }
}

pub(crate) fn deadline(expires_at: OffsetDateTime) -> Instant {
    Instant::now()
        + (expires_at - OffsetDateTime::now_utc())
            .try_into()
            .unwrap_or_default()
}

pub(crate) fn origin_allowed(headers: &HeaderMap, allowed: &[String]) -> bool {
    let Some(origin) = headers.get(ORIGIN) else {
        return true;
    };

    let Ok(origin) = origin.to_str() else {
        return false;
    };

    let host = headers.get(HOST).and_then(|host| host.to_str().ok());

    allowed
        .iter()
        .any(|allowed| allowed.eq_ignore_ascii_case(origin))
        || origin
            .split_once("://")
            .zip(host)
            .is_some_and(|((_, origin), host)| origin.eq_ignore_ascii_case(host))
}
