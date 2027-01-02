use keycloak_auth::ExchangeError;
use reqwest::StatusCode;

use crate::{
    clients::{harness, zumi_api},
    socket::ErrorCode,
};

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("the user has no socket open")]
    NoSocket,
    #[error("could not exchange the user's token: {0}")]
    Exchange(#[from] ExchangeError),
    #[error(transparent)]
    Harness(#[from] harness::Error),
    #[error("could not get the user's settings: {0}")]
    Settings(zumi_api::Error),
    #[error("the stream ended before the run did")]
    Ended,
}

impl Error {
    pub(crate) fn reply(&self) -> (ErrorCode, String) {
        let code = match self {
            Self::Harness(harness::Error::Refused {
                status,
                code,
                message,
            }) => {
                let code = match *status {
                    StatusCode::UNAUTHORIZED | StatusCode::FORBIDDEN => ErrorCode::Unauthorized,
                    StatusCode::NOT_FOUND => ErrorCode::NotFound,
                    StatusCode::PAYMENT_REQUIRED => ErrorCode::DailyLimitReached,
                    StatusCode::CONFLICT if code.as_deref() == Some("research_off") => {
                        ErrorCode::ResearchOff
                    }
                    StatusCode::CONFLICT => ErrorCode::RunInProgress,
                    StatusCode::UNPROCESSABLE_ENTITY => ErrorCode::BadRequest,
                    _ => ErrorCode::HarnessError,
                };

                return (code, message.clone());
            }
            Self::Exchange(ExchangeError::InvalidToken) => ErrorCode::Unauthorized,
            Self::Exchange(ExchangeError::Refused { status, .. }) if !status.is_server_error() => {
                ErrorCode::Unauthorized
            }
            _ => ErrorCode::HarnessError,
        };

        (code, code.message().to_owned())
    }

    pub(crate) fn refused(&self) -> bool {
        matches!(
            self,
            Self::Harness(harness::Error::Refused { status, .. })
                if status.is_client_error()
                    && *status != StatusCode::REQUEST_TIMEOUT
                    && *status != StatusCode::TOO_MANY_REQUESTS
        ) || matches!(
            self,
            Self::Settings(zumi_api::Error::Refused(status))
                if status.is_client_error()
                    && *status != StatusCode::REQUEST_TIMEOUT
                    && *status != StatusCode::TOO_MANY_REQUESTS
        )
    }
}
