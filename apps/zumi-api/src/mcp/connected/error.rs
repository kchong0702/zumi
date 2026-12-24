use rmcp::{
    model::ErrorCode,
    service::{ClientInitializeError, ServiceError},
    transport::streamable_http_client::StreamableHttpError,
};
use tokio::time;

use crate::connections;

pub(super) const NOT_RUN: [ErrorCode; 4] = [
    ErrorCode::INVALID_REQUEST,
    ErrorCode::METHOD_NOT_FOUND,
    ErrorCode::INVALID_PARAMS,
    ErrorCode::MISSING_REQUIRED_CLIENT_CAPABILITY,
];

#[derive(Debug, thiserror::Error)]
pub(super) enum Failure {
    #[error(transparent)]
    Access(#[from] connections::Error),
    #[error(transparent)]
    Connect(#[from] Box<ClientInitializeError>),
    #[error(transparent)]
    Ask(#[from] ServiceError),
    #[error("it didn't answer in time")]
    TimedOut(#[from] time::error::Elapsed),
}

impl Failure {
    fn http(&self) -> Option<&StreamableHttpError<rmcp_reqwest::Error>> {
        let error = match self {
            Self::Connect(error) => match error.as_ref() {
                ClientInitializeError::TransportError { error, .. } => error,
                _ => return None,
            },
            Self::Ask(ServiceError::TransportSend(error)) => error,
            _ => return None,
        };

        error.error.downcast_ref()
    }

    pub(super) fn is_refused_token(&self) -> bool {
        matches!(self.http(), Some(StreamableHttpError::AuthRequired(_)))
    }

    pub(super) fn is_refused(&self) -> bool {
        match self.http() {
            Some(StreamableHttpError::HttpStatus(answer)) => answer.status < 500,
            Some(
                StreamableHttpError::AuthRequired(_)
                | StreamableHttpError::InsufficientScope(_)
                | StreamableHttpError::SessionExpired
                | StreamableHttpError::UnexpectedServerResponse(_),
            ) => true,
            Some(_) => false,
            None => match self {
                Self::Connect(error) => matches!(**error, ClientInitializeError::JsonRpcError(_)),
                Self::Ask(error) => matches!(error, ServiceError::McpError(_)),
                Self::Access(_) | Self::TimedOut(_) => false,
            },
        }
    }

    pub(super) fn may_have_run(&self) -> bool {
        match self {
            Self::TimedOut(_) => true,
            Self::Ask(ServiceError::McpError(error)) => !NOT_RUN.contains(&error.code),
            Self::Ask(_) => match self.http() {
                Some(StreamableHttpError::UnexpectedServerResponse(answer)) => {
                    !answer.starts_with("HTTP 4")
                }
                _ => !self.is_refused(),
            },
            Self::Access(_) | Self::Connect(_) => false,
        }
    }

    pub(super) fn reason(&self) -> String {
        if self.is_refused() {
            "it refused the request".to_owned()
        } else {
            self.to_string()
        }
    }
}
