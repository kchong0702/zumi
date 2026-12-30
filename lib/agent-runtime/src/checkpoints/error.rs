use tonic::{Code, Status};

use crate::{
    domain::{RunId, ThreadStatus},
    proto,
};

#[derive(Debug, thiserror::Error)]
pub enum CheckpointsError {
    #[error("the thread was not found")]
    ThreadNotFound,
    #[error("the thread is {}", status.as_str())]
    ThreadNotIdle {
        status: ThreadStatus,
        active_run_id: Option<RunId>,
    },
    #[error("{0}")]
    InvalidArgument(&'static str),
    #[error(transparent)]
    Database(#[from] sqlx::Error),
}

impl From<CheckpointsError> for Status {
    fn from(error: CheckpointsError) -> Self {
        let message = error.to_string();

        match error {
            CheckpointsError::ThreadNotFound => {
                proto::failure(Code::NotFound, "THREAD_NOT_FOUND", message, [])
            }
            CheckpointsError::ThreadNotIdle {
                status,
                active_run_id,
            } => proto::thread_not_idle(message, status, active_run_id),
            CheckpointsError::InvalidArgument(_) => Status::invalid_argument(message),
            CheckpointsError::Database(error) => proto::database_failure(&error),
        }
    }
}
