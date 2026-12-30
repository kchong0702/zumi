use tonic::{Code, Status};

use crate::{
    domain::{RunId, ThreadStatus},
    proto,
};

#[derive(Debug, thiserror::Error)]
pub enum RunsError {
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
    #[error("the runtime is stopping")]
    Stopping,
    #[error(transparent)]
    Database(#[from] sqlx::Error),
}

impl From<RunsError> for Status {
    fn from(error: RunsError) -> Self {
        let message = error.to_string();

        match error {
            RunsError::RunNotFound => proto::failure(Code::NotFound, "RUN_NOT_FOUND", message, []),
            RunsError::RunOnOtherThread => {
                proto::failure(Code::AlreadyExists, "RUN_ON_OTHER_THREAD", message, [])
            }
            RunsError::ThreadNotFound => {
                proto::failure(Code::NotFound, "THREAD_NOT_FOUND", message, [])
            }
            RunsError::ThreadNotIdle {
                status,
                active_run_id,
            } => proto::thread_not_idle(message, status, active_run_id),
            RunsError::ThreadChanged {
                status,
                interrupted_by,
            } => proto::thread_changed(message, status, interrupted_by),
            RunsError::RunNotQueued => {
                proto::failure(Code::FailedPrecondition, "RUN_NOT_QUEUED", message, [])
            }
            RunsError::YieldsSentNow => Status::invalid_argument(message),
            RunsError::Stopping => Status::unavailable(message),
            RunsError::Database(error) => proto::database_failure(&error),
        }
    }
}
