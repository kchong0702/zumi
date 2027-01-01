use std::time::SystemTime;

use prost_types::Timestamp;
use time::OffsetDateTime;
use tonic::Status;

use self::{
    run::v1::{CancelReason, MultitaskStrategy, Run, RunStatus},
    thread::v1::{Thread, ThreadStatus},
};
use crate::models;

#[allow(clippy::all, clippy::pedantic)]
pub mod checkpoint {
    pub mod v1 {
        tonic::include_proto!("agent_runtime.checkpoint.v1");
    }
}

#[allow(clippy::all, clippy::pedantic)]
pub mod run {
    pub mod v1 {
        tonic::include_proto!("agent_runtime.run.v1");
    }
}

#[allow(clippy::all, clippy::pedantic)]
pub mod thread {
    pub mod v1 {
        tonic::include_proto!("agent_runtime.thread.v1");
    }
}

#[allow(clippy::all, clippy::pedantic)]
pub mod worker {
    pub mod v1 {
        tonic::include_proto!("agent_runtime.worker.v1");
    }
}

pub(crate) fn timestamp(time: OffsetDateTime) -> Timestamp {
    Timestamp::from(SystemTime::from(time))
}

impl From<MultitaskStrategy> for models::MultitaskStrategy {
    fn from(strategy: MultitaskStrategy) -> Self {
        match strategy {
            MultitaskStrategy::Unspecified | MultitaskStrategy::Enqueue => Self::Enqueue,
            MultitaskStrategy::Reject => Self::Reject,
            MultitaskStrategy::Steer => Self::Steer,
            MultitaskStrategy::Interrupt => Self::Interrupt,
        }
    }
}

impl TryFrom<RunStatus> for models::RunStatus {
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

impl From<models::RunStatus> for RunStatus {
    fn from(status: models::RunStatus) -> Self {
        match status {
            models::RunStatus::Queued => Self::Queued,
            models::RunStatus::Pending => Self::Pending,
            models::RunStatus::Running => Self::Running,
            models::RunStatus::Success => Self::Success,
            models::RunStatus::Error => Self::Error,
            models::RunStatus::Interrupted => Self::Interrupted,
            models::RunStatus::Cancelled => Self::Cancelled,
        }
    }
}

impl From<models::MultitaskStrategy> for MultitaskStrategy {
    fn from(strategy: models::MultitaskStrategy) -> Self {
        match strategy {
            models::MultitaskStrategy::Reject => Self::Reject,
            models::MultitaskStrategy::Enqueue => Self::Enqueue,
            models::MultitaskStrategy::Steer => Self::Steer,
            models::MultitaskStrategy::Interrupt => Self::Interrupt,
        }
    }
}

impl From<models::CancelReason> for CancelReason {
    fn from(reason: models::CancelReason) -> Self {
        match reason {
            models::CancelReason::Requested => Self::Requested,
            models::CancelReason::Superseded => Self::Superseded,
            models::CancelReason::Taken => Self::Taken,
        }
    }
}

impl From<models::ThreadStatus> for ThreadStatus {
    fn from(status: models::ThreadStatus) -> Self {
        match status {
            models::ThreadStatus::Idle => Self::Idle,
            models::ThreadStatus::Busy => Self::Busy,
            models::ThreadStatus::Interrupted => Self::Interrupted,
            models::ThreadStatus::Deleted => Self::Unspecified,
        }
    }
}

impl From<models::Thread> for Thread {
    fn from(thread: models::Thread) -> Self {
        Self {
            thread_id: thread.id.to_string(),
            status: ThreadStatus::from(thread.status).into(),
            active_run_id: thread.active_run_id.map(|id| id.to_string()),
            interrupted_by: thread.interrupted_by.map(|id| id.to_string()),
        }
    }
}

impl From<models::Run> for Run {
    fn from(run: models::Run) -> Self {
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
