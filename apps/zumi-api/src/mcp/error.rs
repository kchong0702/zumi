use axum::{
    Json,
    http::StatusCode,
    response::{IntoResponse, Response},
};
use rmcp::ErrorData;
use serde::Serialize;
use serde_json::json;

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("count must be from 1 to {0}")]
    Count(u8),
    #[error("the run token's scope does not cover the tool")]
    OutOfScope,
    #[error("the call carries no verified user")]
    NoUser,
    #[error("the call needs an Idempotency-Key")]
    NoCallId,
    #[error("the user has no such skill")]
    NoSkill,
    #[error("could not encode the results: {0}")]
    Encode(#[from] serde_json::Error),
}

impl From<Error> for ErrorData {
    fn from(error: Error) -> Self {
        match error {
            Error::Count(_) | Error::NoCallId | Error::NoSkill => {
                Self::invalid_params(error.to_string(), None)
            }
            Error::OutOfScope => Self::invalid_request("This run may not use the tool.", None),
            Error::NoUser | Error::Encode(_) => {
                tracing::warn!(%error, "an MCP tool call failed");
                Self::internal_error("The MCP server could not run the tool. Try again.", None)
            }
        }
    }
}

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum ErrorCode {
    Forbidden,
    RunEnded,
    Unavailable,
}

impl ErrorCode {
    fn message(self) -> &'static str {
        match self {
            Self::Forbidden => "The call names no run of this user.",
            Self::RunEnded => "The run has ended.",
            Self::Unavailable => "The MCP server is unavailable right now. Try again.",
        }
    }
}

#[derive(Debug, thiserror::Error)]
pub(crate) enum Refusal {
    #[error("the call names no run of the user")]
    NoRun,
    #[error("the run has ended")]
    Ended,
    #[error("could not read the run: {0}")]
    Database(#[from] sqlx::Error),
}

impl IntoResponse for Refusal {
    fn into_response(self) -> Response {
        let (status, code) = match self {
            Self::NoRun => (StatusCode::FORBIDDEN, ErrorCode::Forbidden),
            Self::Ended => (StatusCode::FORBIDDEN, ErrorCode::RunEnded),
            Self::Database(_) => {
                tracing::warn!(error = %self, "the MCP server could not check the run");
                (StatusCode::SERVICE_UNAVAILABLE, ErrorCode::Unavailable)
            }
        };

        (
            status,
            Json(json!({ "code": code, "message": code.message() })),
        )
            .into_response()
    }
}
