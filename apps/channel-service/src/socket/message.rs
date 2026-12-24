use axum::extract::ws::Utf8Bytes;
use serde::{Deserialize, Serialize};
use serde_json::value::RawValue;
use time::OffsetDateTime;
use uuid::Uuid;

use crate::{
    harness::{ApprovalDecision, EventId, Mode, PlanDecision},
    runs::RunId,
};

#[derive(Debug, Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum ErrorCode {
    BadRequest,
    Unauthorized,
    NotFound,
    RunInProgress,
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
        id: RunId,
        thread_id: Uuid,
        #[serde(default)]
        mode: Mode,
        open_note: Option<String>,
        timezone: Option<String>,
        interrupt_id: Option<String>,
        #[serde(default)]
        text: String,
    },
    DecidePlan {
        id: RunId,
        thread_id: Uuid,
        interrupt_id: String,
        decision: PlanDecision,
    },
    DecideApproval {
        id: RunId,
        thread_id: Uuid,
        interrupt_id: String,
        decision: ApprovalDecision,
    },
    Resume {
        run_id: RunId,
        #[serde(default)]
        last_event_id: EventId,
    },
    Cancel {
        run_id: RunId,
    },
    Edit {
        run_id: RunId,
        #[serde(default)]
        text: String,
    },
    Delete {
        run_id: RunId,
    },
    SendNow {
        run_id: RunId,
    },
}

impl ClientMessage {
    pub(crate) fn parse(data: &[u8]) -> Result<Self, String> {
        serde_json::from_slice(data).map_err(|_| match serde_json::from_slice::<Tagged>(data) {
            Err(_) => "A message must be a JSON object.".to_owned(),
            Ok(tagged) => match tagged.kind.as_str() {
                "auth" => "auth needs a token.".to_owned(),
                "message" => "message needs a UUID id and threadId, and a known mode.".to_owned(),
                "decide_plan" => "decide_plan needs a UUID id and threadId, an \
                    interruptId and a decision: start, edit with a change, or discard."
                    .to_owned(),
                "decide_approval" => "decide_approval needs a UUID id and threadId, an \
                    interruptId and a decision: allow, always_allow, edit with args, deny, or \
                    choose with a choice."
                    .to_owned(),
                "resume" => "resume needs a runId and a lastEventId of 0 or more.".to_owned(),
                "cancel" | "edit" | "delete" | "send_now" => {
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
        run_id: RunId,
        #[serde(skip_serializing_if = "Option::is_none")]
        event_id: Option<EventId>,
        event: Box<RawValue>,
    },
    Status {
        run_id: RunId,
        #[serde(flatten)]
        state: StreamState,
    },
    Error {
        #[serde(skip_serializing_if = "Option::is_none")]
        run_id: Option<RunId>,
        code: ErrorCode,
        message: String,
    },
}

impl ServerMessage {
    pub(crate) fn error(run_id: Option<RunId>, code: ErrorCode) -> Self {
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
