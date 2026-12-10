use axum::{
    Json,
    extract::rejection::{PathRejection, QueryRejection},
    http::{StatusCode, header::WWW_AUTHENTICATE},
    response::{IntoResponse, Response},
};
use keycloak_auth::ExchangeError;
use serde::Serialize;
use serde_json::json;

#[derive(Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
enum ErrorCode {
    Unauthorized,
    NotFound,
    InvalidRequest,
    HarnessUnavailable,
}

impl ErrorCode {
    fn message(self) -> &'static str {
        match self {
            Self::Unauthorized => "Your session has ended. Sign in again.",
            Self::NotFound => "There is no such agent or thread.",
            Self::InvalidRequest => "The query is not valid.",
            Self::HarnessUnavailable => "Chat history is unavailable right now. Try again.",
        }
    }
}

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("no such agent or thread")]
    NotFound,
    #[error("the query is invalid")]
    Invalid,
    #[error("could not exchange the app's token: {0}")]
    Exchange(#[from] ExchangeError),
    #[error("the harness call failed: {0}")]
    Harness(#[from] reqwest::Error),
    #[error("the harness answered {0}")]
    Refused(StatusCode),
}

impl From<QueryRejection> for Error {
    fn from(_: QueryRejection) -> Self {
        Self::Invalid
    }
}

impl From<PathRejection> for Error {
    fn from(_: PathRejection) -> Self {
        Self::NotFound
    }
}

impl IntoResponse for Error {
    fn into_response(self) -> Response {
        let (status, code) = match &self {
            Self::Exchange(error) if error.token_invalid() => {
                tracing::info!("the user's session has ended");
                (StatusCode::UNAUTHORIZED, ErrorCode::Unauthorized)
            }
            Self::NotFound => (StatusCode::NOT_FOUND, ErrorCode::NotFound),
            Self::Invalid => (StatusCode::UNPROCESSABLE_ENTITY, ErrorCode::InvalidRequest),
            Self::Exchange(_) | Self::Harness(_) | Self::Refused(_) => {
                tracing::warn!(error = %self, "chat history is unavailable");
                (StatusCode::BAD_GATEWAY, ErrorCode::HarnessUnavailable)
            }
        };
        let body = Json(json!({ "code": code, "message": code.message() }));
        if code == ErrorCode::Unauthorized {
            return (
                status,
                [(WWW_AUTHENTICATE, r#"Bearer error="invalid_token""#)],
                body,
            )
                .into_response();
        }
        (status, body).into_response()
    }
}
