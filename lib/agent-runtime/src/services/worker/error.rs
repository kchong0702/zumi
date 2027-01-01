use crate::services::error::ServiceError;

#[derive(Debug, thiserror::Error)]
pub enum WorkerError {
    #[error("{0}")]
    InvalidFrame(String),
    #[error(transparent)]
    Database(#[from] sqlx::Error),
}

impl From<ServiceError> for WorkerError {
    fn from(error: ServiceError) -> Self {
        match error {
            ServiceError::Database(error) => Self::Database(error),
            error => Self::InvalidFrame(error.to_string()),
        }
    }
}
