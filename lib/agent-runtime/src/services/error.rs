use std::{collections::HashMap, str::FromStr};

use tonic::{Code, Status};
use tonic_types::{ErrorDetails, StatusExt};
use tracing::error;

use crate::{
    domain::{RunId, ThreadStatus},
    storage::StorageError,
    worker::WorkerError,
};

const ERROR_DOMAIN: &str = "agent-runtime";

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

impl From<StorageError> for Status {
    fn from(error: StorageError) -> Self {
        let message = error.to_string();

        match error {
            StorageError::RunNotFound => failure(Code::NotFound, "RUN_NOT_FOUND", message, []),
            StorageError::RunOnOtherThread => {
                failure(Code::AlreadyExists, "RUN_ON_OTHER_THREAD", message, [])
            }
            StorageError::ThreadNotFound => {
                failure(Code::NotFound, "THREAD_NOT_FOUND", message, [])
            }
            StorageError::ThreadNotIdle {
                status,
                active_run_id,
            } => thread_not_idle(message, status, active_run_id),
            StorageError::ThreadChanged {
                status,
                interrupted_by,
            } => thread_changed(message, status, interrupted_by),
            StorageError::RunNotQueued => {
                failure(Code::FailedPrecondition, "RUN_NOT_QUEUED", message, [])
            }
            StorageError::YieldsSentNow | StorageError::InvalidArgument(_) => {
                Status::invalid_argument(message)
            }
            StorageError::Database(error) => database_failure(&error),
        }
    }
}

impl From<WorkerError> for Status {
    fn from(error: WorkerError) -> Self {
        match error {
            WorkerError::InvalidFrame(message) => Status::invalid_argument(message),
            WorkerError::Database(error) => database_failure(&error),
        }
    }
}
