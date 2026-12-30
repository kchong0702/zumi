use tonic::Status;

use crate::proto;

#[derive(Debug, thiserror::Error)]
pub enum EndsError {
    #[error(transparent)]
    Database(#[from] sqlx::Error),
}

impl From<EndsError> for Status {
    fn from(error: EndsError) -> Self {
        match error {
            EndsError::Database(error) => proto::database_failure(&error),
        }
    }
}
