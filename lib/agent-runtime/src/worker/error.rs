use tonic::Status;

use crate::{checkpoints::CheckpointsError, proto};

#[derive(Debug, thiserror::Error)]
pub enum WorkerError {
    #[error("{0}")]
    InvalidFrame(String),
    #[error(transparent)]
    Database(#[from] sqlx::Error),
}

impl From<CheckpointsError> for WorkerError {
    fn from(error: CheckpointsError) -> Self {
        match error {
            CheckpointsError::Database(error) => Self::Database(error),
            error => Self::InvalidFrame(error.to_string()),
        }
    }
}

impl From<WorkerError> for Status {
    fn from(error: WorkerError) -> Self {
        match error {
            WorkerError::InvalidFrame(message) => Status::invalid_argument(message),
            WorkerError::Database(error) => proto::database_failure(&error),
        }
    }
}
