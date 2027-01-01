use std::{collections::HashMap, str::FromStr};

use tonic::{Code, Status};
use tonic_types::{ErrorDetails, StatusExt};
use tracing::error;

use crate::domain::{RunId, ThreadStatus};

use super::worker::WorkerError;

const ERROR_DOMAIN: &str = "agent-runtime";

#[derive(Debug, thiserror::Error)]
pub(crate) enum ServiceError {
    #[error("the run was not found")]
    RunNotFound,
    #[error("the run id belongs to a run on another thread")]
    RunOnOtherThread,
    #[error("the thread was not found")]
    ThreadNotFound,
    #[error("the thread is {}", status.as_str())]
    ThreadNotIdle {
        status: ThreadStatus,
        active_run_id: Option<RunId>,
    },
    #[error("the thread is not interrupted by the given run")]
    ThreadChanged {
        status: ThreadStatus,
        interrupted_by: Option<RunId>,
    },
    #[error("the run is not queued")]
    RunNotQueued,
    #[error("a run that yields can't be sent now")]
    YieldsSentNow,
    #[error("{0}")]
    InvalidArgument(&'static str),
    #[error(transparent)]
    Database(#[from] sqlx::Error),
}

fn failure(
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

fn thread_not_idle(message: String, status: ThreadStatus, active_run_id: Option<RunId>) -> Status {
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

fn thread_changed(message: String, status: ThreadStatus, interrupted_by: Option<RunId>) -> Status {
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

fn database_failure(cause: &sqlx::Error) -> Status {
    error!(error = %cause, "a database call failed");

    Status::internal("the runtime's database call failed")
}

pub(crate) fn parse_id<T: FromStr>(field: &str, text: &str) -> Result<T, Status> {
    text.parse()
        .map_err(|_| Status::invalid_argument(format!("{field} must be a UUID")))
}

impl From<ServiceError> for Status {
    fn from(error: ServiceError) -> Self {
        let message = error.to_string();

        match error {
            ServiceError::RunNotFound => failure(Code::NotFound, "RUN_NOT_FOUND", message, []),
            ServiceError::RunOnOtherThread => {
                failure(Code::AlreadyExists, "RUN_ON_OTHER_THREAD", message, [])
            }
            ServiceError::ThreadNotFound => {
                failure(Code::NotFound, "THREAD_NOT_FOUND", message, [])
            }
            ServiceError::ThreadNotIdle {
                status,
                active_run_id,
            } => thread_not_idle(message, status, active_run_id),
            ServiceError::ThreadChanged {
                status,
                interrupted_by,
            } => thread_changed(message, status, interrupted_by),
            ServiceError::RunNotQueued => {
                failure(Code::FailedPrecondition, "RUN_NOT_QUEUED", message, [])
            }
            ServiceError::YieldsSentNow | ServiceError::InvalidArgument(_) => {
                Status::invalid_argument(message)
            }
            ServiceError::Database(error) => database_failure(&error),
        }
    }
}

impl From<WorkerError> for Status {
    fn from(error: WorkerError) -> Self {
        match error {
            WorkerError::InvalidMessage(message) => Status::invalid_argument(message),
            WorkerError::Database(error) => database_failure(&error),
        }
    }
}
