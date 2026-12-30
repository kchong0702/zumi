use std::{collections::HashMap, str::FromStr, time::SystemTime};

use prost_types::Timestamp;
use time::OffsetDateTime;
use tonic::{Code, Status};
use tonic_types::{ErrorDetails, StatusExt};
use tracing::error;

use crate::domain;

#[allow(clippy::all, clippy::pedantic)]
mod generated {
    tonic::include_proto!("agent_runtime.v1");
}

pub use generated::*;

const ERROR_DOMAIN: &str = "agent-runtime";

pub(crate) fn failure(
    code: Code,
    reason: &str,
    message: impl Into<String>,
    metadata: impl IntoIterator<Item = (&'static str, String)>,
) -> Status {
    let metadata: HashMap<String, String> = metadata
        .into_iter()
        .map(|(key, value)| (key.to_owned(), value))
        .collect();

    Status::with_error_details(
        code,
        message,
        ErrorDetails::with_error_info(reason, ERROR_DOMAIN, metadata),
    )
}

pub(crate) fn thread_not_idle(
    message: String,
    status: domain::ThreadStatus,
    active_run_id: Option<domain::RunId>,
) -> Status {
    let metadata = [("thread_status", status.as_str().to_owned())]
        .into_iter()
        .chain(active_run_id.map(|id| ("active_run_id", id.to_string())));

    failure(
        Code::FailedPrecondition,
        "THREAD_NOT_IDLE",
        message,
        metadata,
    )
}

pub(crate) fn thread_changed(
    message: String,
    status: domain::ThreadStatus,
    interrupted_by: Option<domain::RunId>,
) -> Status {
    let metadata = [("thread_status", status.as_str().to_owned())]
        .into_iter()
        .chain(interrupted_by.map(|id| ("interrupted_by", id.to_string())));

    failure(
        Code::FailedPrecondition,
        "THREAD_CHANGED",
        message,
        metadata,
    )
}

pub(crate) fn database_failure(cause: &sqlx::Error) -> Status {
    error!(error = %cause, "a database call failed");

    Status::internal("the runtime's database call failed")
}

pub(crate) fn parse_id<T: FromStr>(field: &str, text: &str) -> Result<T, Status> {
    text.parse()
        .map_err(|_| Status::invalid_argument(format!("{field} must be a UUID")))
}

pub(crate) fn timestamp(time: OffsetDateTime) -> Timestamp {
    Timestamp::from(SystemTime::from(time))
}

impl From<MultitaskStrategy> for domain::MultitaskStrategy {
    fn from(strategy: MultitaskStrategy) -> Self {
        match strategy {
            MultitaskStrategy::Unspecified | MultitaskStrategy::Enqueue => Self::Enqueue,
            MultitaskStrategy::Reject => Self::Reject,
            MultitaskStrategy::Steer => Self::Steer,
            MultitaskStrategy::Now => Self::Now,
        }
    }
}

impl TryFrom<RunStatus> for domain::RunStatus {
    type Error = Status;

    fn try_from(status: RunStatus) -> Result<Self, Status> {
        match status {
            RunStatus::Unspecified => Err(Status::invalid_argument("a run status is unspecified")),
            RunStatus::Queued => Ok(Self::Queued),
            RunStatus::Pending => Ok(Self::Pending),
            RunStatus::Running => Ok(Self::Running),
            RunStatus::Success => Ok(Self::Success),
            RunStatus::Error => Ok(Self::Error),
            RunStatus::Interrupted => Ok(Self::Interrupted),
            RunStatus::Cancelled => Ok(Self::Cancelled),
        }
    }
}

impl From<domain::RunStatus> for RunStatus {
    fn from(status: domain::RunStatus) -> Self {
        match status {
            domain::RunStatus::Queued => Self::Queued,
            domain::RunStatus::Pending => Self::Pending,
            domain::RunStatus::Running => Self::Running,
            domain::RunStatus::Success => Self::Success,
            domain::RunStatus::Error => Self::Error,
            domain::RunStatus::Interrupted => Self::Interrupted,
            domain::RunStatus::Cancelled => Self::Cancelled,
        }
    }
}

impl From<domain::MultitaskStrategy> for MultitaskStrategy {
    fn from(strategy: domain::MultitaskStrategy) -> Self {
        match strategy {
            domain::MultitaskStrategy::Reject => Self::Reject,
            domain::MultitaskStrategy::Enqueue => Self::Enqueue,
            domain::MultitaskStrategy::Steer => Self::Steer,
            domain::MultitaskStrategy::Now => Self::Now,
        }
    }
}

impl From<domain::CancelReason> for CancelReason {
    fn from(reason: domain::CancelReason) -> Self {
        match reason {
            domain::CancelReason::Requested => Self::Requested,
            domain::CancelReason::Superseded => Self::Superseded,
            domain::CancelReason::Taken => Self::Taken,
        }
    }
}

impl From<domain::ThreadStatus> for ThreadStatus {
    fn from(status: domain::ThreadStatus) -> Self {
        match status {
            domain::ThreadStatus::Idle => Self::Idle,
            domain::ThreadStatus::Busy => Self::Busy,
            domain::ThreadStatus::Interrupted => Self::Interrupted,
            domain::ThreadStatus::Deleted => Self::Unspecified,
        }
    }
}

impl From<domain::Thread> for Thread {
    fn from(thread: domain::Thread) -> Self {
        Self {
            thread_id: thread.id.to_string(),
            status: ThreadStatus::from(thread.status).into(),
            active_run_id: thread.active_run_id.map(|id| id.to_string()),
            interrupted_by: thread.interrupted_by.map(|id| id.to_string()),
        }
    }
}

impl From<domain::Run> for Run {
    fn from(run: domain::Run) -> Self {
        Self {
            run_id: run.id.to_string(),
            thread_id: run.thread_id.to_string(),
            graph_id: run.graph_id,
            status: RunStatus::from(run.status).into(),
            multitask_strategy: MultitaskStrategy::from(run.multitask_strategy).into(),
            yields: run.yields,
            attempt: run.attempt,
            drains: run.drains,
            cancel_reason: run
                .cancel_reason
                .map(|reason| CancelReason::from(reason).into()),
            error_code: run.error_code,
            error: run.error,
            result: run.result,
            taken_by: run.taken_by.map(|id| id.to_string()),
            traceparent: run.traceparent,
            created_at: Some(timestamp(run.created_at)),
            started_at: run.started_at.map(timestamp),
            ended_at: run.ended_at.map(timestamp),
        }
    }
}
