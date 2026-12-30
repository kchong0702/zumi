use axum::{
    Json,
    extract::rejection::{BytesRejection, PathRejection},
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde::Serialize;
use serde_json::{Value, json};

use crate::{auth, clients::storage};

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum ErrorCode {
    InvalidRequest,
    NotFound,
    SourcesUnavailable,
}

impl ErrorCode {
    fn message(self) -> &'static str {
        match self {
            Self::InvalidRequest => "The request is not valid.",
            Self::NotFound => "There is no such source file.",
            Self::SourcesUnavailable => "Source files are unavailable right now. Try again.",
        }
    }

    fn body(self) -> Json<Value> {
        Json(json!({ "code": self, "message": self.message() }))
    }
}

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("the request is invalid")]
    Invalid,
    #[error("no such source file")]
    NotFound,
    #[error("{0}")]
    Auth(#[from] auth::Error),
    #[error("{0}")]
    Storage(#[from] storage::Error),
}

impl From<PathRejection> for Error {
    fn from(_: PathRejection) -> Self {
        Self::NotFound
    }
}

impl From<BytesRejection> for Error {
    fn from(_: BytesRejection) -> Self {
        Self::Invalid
    }
}

impl IntoResponse for Error {
    fn into_response(self) -> Response {
        let (status, code) = match self {
            Self::Auth(error) => return error.into_response(),
            Self::Invalid => (StatusCode::UNPROCESSABLE_ENTITY, ErrorCode::InvalidRequest),
            Self::NotFound => (StatusCode::NOT_FOUND, ErrorCode::NotFound),
            Self::Storage(_) => {
                tracing::warn!(error = %self, "source files are unavailable");
                (StatusCode::BAD_GATEWAY, ErrorCode::SourcesUnavailable)
            }
        };

        (status, code.body()).into_response()
    }
}
