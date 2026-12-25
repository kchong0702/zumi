use crate::{auth, history};

#[derive(Debug, thiserror::Error)]
pub(super) enum Error {
    #[error("{0}")]
    Auth(#[from] auth::Error),
    #[error("{0}")]
    History(#[from] history::Error),
}
