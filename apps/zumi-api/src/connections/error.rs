use crate::vault::SealError;

/// Why a provider didn't do what was asked.
#[derive(Debug, thiserror::Error)]
pub enum ProviderError {
    #[error("the provider no longer accepts the code or token")]
    Refused,
    #[error("the provider failed: {0}")]
    Failed(String),
    #[error("the provider could not be reached: {0}")]
    Http(#[from] reqwest::Error),
}

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("no such provider is set up")]
    NotSetUp,
    #[error("the user did not grant the access, or the code was refused")]
    NotGranted,
    #[error("the user must connect the account again")]
    ReconnectNeeded,
    #[error("the refresh stopped: {0}")]
    Stopped(#[from] tokio::task::JoinError),
    #[error("{0}")]
    Provider(ProviderError),
    #[error("{0}")]
    Seal(#[from] SealError),
    #[error("the tokens could not be encoded: {0}")]
    Encode(#[from] serde_json::Error),
    #[error("the database failed: {0}")]
    Database(#[from] sqlx::Error),
}
