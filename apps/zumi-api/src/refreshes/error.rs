use crate::{auth, clients::harness};

#[derive(Debug, thiserror::Error)]
pub(super) enum Error {
    #[error("{0}")]
    Auth(#[from] auth::Error),
    #[error("{0}")]
    Harness(#[from] harness::Error),
    #[error("the database failed: {0}")]
    Database(#[from] sqlx::Error),
}
