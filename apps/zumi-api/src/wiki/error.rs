use axum::{
    Json,
    extract::rejection::JsonRejection,
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde::Serialize;
use serde_json::{Value, json};

use crate::auth;

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum ErrorCode {
    InvalidRequest,
    WikiUnavailable,
}

impl ErrorCode {
    fn message(self) -> &'static str {
        match self {
            Self::InvalidRequest => "The request is not valid.",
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
    #[error("{0}")]
    Auth(#[from] auth::Error),
    #[error("the Gitea call failed: {0}")]
    Gitea(#[from] reqwest::Error),
    #[error("Gitea answered {0}")]
    Refused(StatusCode),
}

impl From<JsonRejection> for Error {
    fn from(_: JsonRejection) -> Self {
        Self::Invalid
    }
}

impl IntoResponse for Error {
    fn into_response(self) -> Response {
        let (status, code) = match self {
            Self::Auth(error) => return error.into_response(),
            Self::Invalid => (StatusCode::UNPROCESSABLE_ENTITY, ErrorCode::InvalidRequest),
            Self::Gitea(_) | Self::Refused(_) => {
                tracing::warn!(error = %self, "the wiki is unavailable");
                (StatusCode::BAD_GATEWAY, ErrorCode::WikiUnavailable)
            }
        };

        (status, code.body()).into_response()
    }
}
