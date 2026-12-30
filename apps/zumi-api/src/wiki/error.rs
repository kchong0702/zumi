use axum::{
    Json,
    extract::rejection::{JsonRejection, PathRejection},
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde::Serialize;
use serde_json::{Value, json};

use crate::{auth, clients::harness};

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum ErrorCode {
    InvalidRequest,
    NotFound,
    FileChanged,
    WikiUnavailable,
}

impl ErrorCode {
    fn message(self) -> &'static str {
        match self {
            Self::InvalidRequest => "The request is not valid.",
            Self::NotFound => "There is no such note or file.",
            Self::FileChanged => "This file changed since you opened it, so nothing was saved.",
            Self::WikiUnavailable => "Your notes are unavailable right now. Try again.",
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
    #[error("no such note or file")]
    NotFound,
    #[error("the file changed since the app read it")]
    FileChanged,
    #[error("{0}")]
    Auth(#[from] auth::Error),
    #[error("{0}")]
    Harness(#[from] harness::Error),
    #[error("the Gitea call failed: {0}")]
    Gitea(#[from] reqwest::Error),
    #[error("Gitea answered {0}")]
    Refused(StatusCode),
    #[error("Gitea sent none of the files asked for")]
    NoFiles,
    #[error("Gitea sent a page that isn't base64: {0}")]
    Encoding(#[from] base64::DecodeError),
}

impl From<JsonRejection> for Error {
    fn from(_: JsonRejection) -> Self {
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
        let (status, code) = match self {
            Self::Auth(error) => return error.into_response(),
            Self::Harness(error) => return error.into_response(),
            Self::NotFound => (StatusCode::NOT_FOUND, ErrorCode::NotFound),
            Self::Invalid => (StatusCode::UNPROCESSABLE_ENTITY, ErrorCode::InvalidRequest),
            Self::FileChanged => (StatusCode::CONFLICT, ErrorCode::FileChanged),
            Self::Gitea(_) | Self::Refused(_) | Self::NoFiles | Self::Encoding(_) => {
                tracing::warn!(error = %self, "the wiki is unavailable");
                (StatusCode::BAD_GATEWAY, ErrorCode::WikiUnavailable)
            }
        };

        (status, code.body()).into_response()
    }
}
