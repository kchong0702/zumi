use crate::models::{RunId, ThreadStatus};

#[derive(Debug, thiserror::Error)]
pub(crate) enum StorageError {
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
