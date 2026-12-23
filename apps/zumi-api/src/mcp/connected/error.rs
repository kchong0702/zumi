use rmcp::{
    service::{ClientInitializeError, ServiceError},
    transport::streamable_http_client::StreamableHttpError,
};
use tokio::time;

use crate::connections;

#[derive(Debug, thiserror::Error)]
pub(super) enum Failure {
    #[error("{0}")]
    Access(#[from] connections::Error),
    #[error("the connection failed: {0}")]
    Connect(#[from] Box<ClientInitializeError>),
    #[error("the request failed: {0}")]
    Ask(#[from] ServiceError),
    #[error("it didn't answer in time")]
    TimedOut(#[from] time::error::Elapsed),
}

impl Failure {
    pub(super) fn is_refused_token(&self) -> bool {
        match self {
            Self::Connect(error) => error.auth_challenge().is_some(),
            Self::Ask(error) => error.auth_challenge().is_some(),
            Self::Access(_) | Self::TimedOut(_) => false,
        }
    }
}
