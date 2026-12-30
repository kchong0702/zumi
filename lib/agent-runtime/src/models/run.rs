use std::{fmt, str::FromStr};

use time::OffsetDateTime;
use uuid::Uuid;

use super::ThreadId;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct RunId(Uuid);

impl From<Uuid> for RunId {
    fn from(id: Uuid) -> Self {
        Self(id)
    }
}

impl From<RunId> for Uuid {
    fn from(id: RunId) -> Self {
        id.0
    }
}

impl FromStr for RunId {
    type Err = uuid::Error;

    fn from_str(text: &str) -> Result<Self, Self::Err> {
        Uuid::parse_str(text).map(Self)
    }
}

impl fmt::Display for RunId {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.fmt(f)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RunStatus {
    Queued,
    Pending,
    Running,
    Success,
    Error,
    Interrupted,
    Cancelled,
}

impl RunStatus {
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Queued => "queued",
            Self::Pending => "pending",
            Self::Running => "running",
            Self::Success => "success",
            Self::Error => "error",
            Self::Interrupted => "interrupted",
            Self::Cancelled => "cancelled",
        }
    }

    #[must_use]
    pub fn is_active(self) -> bool {
        matches!(self, Self::Pending | Self::Running)
    }

    #[must_use]
    pub fn is_ended(self) -> bool {
        matches!(
            self,
            Self::Success | Self::Error | Self::Interrupted | Self::Cancelled
        )
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum MultitaskStrategy {
    Reject,
    Enqueue,
    Steer,
    Now,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CancelReason {
    Requested,
    Superseded,
    Taken,
}

#[derive(Debug, Clone)]
pub struct Run {
    pub id: RunId,
    pub thread_id: ThreadId,
    pub graph_id: String,
    pub status: RunStatus,
    pub multitask_strategy: MultitaskStrategy,
    pub yields: bool,
    pub attempt: i32,
    pub drains: i32,
    pub cancel_reason: Option<CancelReason>,
    pub error_code: Option<String>,
    pub error: Option<String>,
    pub result: Option<Vec<u8>>,
    pub taken_by: Option<RunId>,
    pub traceparent: Option<String>,
    pub created_at: OffsetDateTime,
    pub started_at: Option<OffsetDateTime>,
    pub ended_at: Option<OffsetDateTime>,
}
