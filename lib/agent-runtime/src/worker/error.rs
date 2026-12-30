use crate::storage::StorageError;

#[derive(Debug, thiserror::Error)]
pub enum WorkerError {
    #[error("{0}")]
    InvalidFrame(String),
    #[error(transparent)]
    Database(#[from] sqlx::Error),
}

impl From<StorageError> for WorkerError {
    fn from(error: StorageError) -> Self {
        match error {
            StorageError::Database(error) => Self::Database(error),
            error => Self::InvalidFrame(error.to_string()),
        }
    }
}
