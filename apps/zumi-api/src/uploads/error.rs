use axum::{
    Json,
    extract::rejection::{BytesRejection, PathRejection},
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde::Serialize;
use serde_json::json;

use crate::clients::storage;

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum ErrorCode {
    InvalidRequest,
    NotFound,
    FileTooLarge,
    UnsupportedFile,
    UploadsUnavailable,
}

impl ErrorCode {
    fn message(self) -> &'static str {
        match self {
            Self::InvalidRequest => "The request is not valid.",
            Self::NotFound => "There is no such uploaded file.",
            Self::FileTooLarge => "The file is too large.",
            Self::UnsupportedFile => {
                "Only pictures and PDF, Word, web page, code and text files can be read."
            }
            Self::UploadsUnavailable => "Files can't be uploaded right now. Try again.",
        }
    }
}

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("the request is invalid")]
    Invalid,
    #[error("no such uploaded file")]
    NotFound,
    #[error("the file is too large")]
    TooLarge,
    #[error("the file is of a kind that can't be read")]
    Unsupported,
    #[error("{0}")]
    Storage(#[from] storage::Error),
}

impl From<PathRejection> for Error {
    fn from(_: PathRejection) -> Self {
        Self::NotFound
    }
}

impl From<BytesRejection> for Error {
    fn from(rejection: BytesRejection) -> Self {
        if rejection.status() == StatusCode::PAYLOAD_TOO_LARGE {
            return Self::TooLarge;
        }

        Self::Invalid
    }
}

impl IntoResponse for Error {
    fn into_response(self) -> Response {
        let (status, code) = match self {
            Self::Invalid => (StatusCode::UNPROCESSABLE_ENTITY, ErrorCode::InvalidRequest),
            Self::NotFound => (StatusCode::NOT_FOUND, ErrorCode::NotFound),
            Self::TooLarge => (StatusCode::PAYLOAD_TOO_LARGE, ErrorCode::FileTooLarge),
            Self::Unsupported => (
                StatusCode::UNSUPPORTED_MEDIA_TYPE,
                ErrorCode::UnsupportedFile,
            ),
            Self::Storage(_) => {
                tracing::warn!(error = %self, "uploaded files are unavailable");
                (StatusCode::BAD_GATEWAY, ErrorCode::UploadsUnavailable)
            }
        };

        (
            status,
            Json(json!({ "code": code, "message": code.message() })),
        )
            .into_response()
    }
}
