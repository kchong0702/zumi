use tonic::{Code, Status};

use crate::{
    domain::{RunId, ThreadStatus},
    proto,
};

#[derive(Debug, thiserror::Error)]
pub enum ThreadsError {
    #[error("the thread was not found")]
    ThreadNotFound,
    #[error("the thread is not interrupted by the given run")]
    ThreadChanged {
        status: ThreadStatus,
        interrupted_by: Option<RunId>,
    },
    #[error(transparent)]
    Database(#[from] sqlx::Error),
}

impl From<ThreadsError> for Status {
    fn from(error: ThreadsError) -> Self {
        let message = error.to_string();

        match error {
            ThreadsError::ThreadNotFound => {
                proto::failure(Code::NotFound, "THREAD_NOT_FOUND", message, [])
            }
            ThreadsError::ThreadChanged {
                status,
                interrupted_by,
            } => proto::thread_changed(message, status, interrupted_by),
            ThreadsError::Database(error) => proto::database_failure(&error),
        }
    }
}
