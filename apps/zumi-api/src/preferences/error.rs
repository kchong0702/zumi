use axum::{
    Json,
    extract::rejection::{JsonRejection, PathRejection},
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde::Serialize;
use serde_json::json;

#[derive(Clone, Copy, Debug, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum ErrorCode {
    InvalidRequest,
    NotFound,
    SettingsNotLoaded,
    SettingsNotApplied,
    ApprovalsNotLoaded,
    AlwaysAllowedNotChanged,
    AlwaysAllowedNotAdded,
}

impl ErrorCode {
    fn message(self) -> &'static str {
        match self {
            Self::InvalidRequest => "The request is not valid.",
            Self::NotFound => "There is no such tool or user.",
            Self::SettingsNotLoaded => "Unable to load your settings right now. Try again.",
            Self::SettingsNotApplied => "Unable to apply your settings right now. Try again.",
            Self::ApprovalsNotLoaded => "Unable to load what needs your OK right now. Try again.",
            Self::AlwaysAllowedNotChanged => "Unable to turn this off right now. Try again.",
            Self::AlwaysAllowedNotAdded => "Unable to always allow this tool right now. Try again.",
        }
    }
}

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("the request is invalid")]
    Invalid,
    #[error("there is no such tool or user")]
    NotFound,
    #[error("the database failed: {error}")]
    Database { error: sqlx::Error, code: ErrorCode },
}

impl Error {
    pub(crate) fn loading_settings(error: sqlx::Error) -> Self {
        Self::Database {
            error,
            code: ErrorCode::SettingsNotLoaded,
        }
    }

    pub(crate) fn applying_settings(error: sqlx::Error) -> Self {
        Self::Database {
            error,
            code: ErrorCode::SettingsNotApplied,
        }
    }

    pub(crate) fn loading_approvals(error: sqlx::Error) -> Self {
        Self::Database {
            error,
            code: ErrorCode::ApprovalsNotLoaded,
        }
    }

    pub(crate) fn changing_always_allowed(error: sqlx::Error) -> Self {
        Self::Database {
            error,
            code: ErrorCode::AlwaysAllowedNotChanged,
        }
    }

    pub(crate) fn adding_always_allowed(error: sqlx::Error) -> Self {
        Self::Database {
            error,
            code: ErrorCode::AlwaysAllowedNotAdded,
        }
    }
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
        let (status, code) = match &self {
            Self::Invalid => (StatusCode::UNPROCESSABLE_ENTITY, ErrorCode::InvalidRequest),
            Self::NotFound => (StatusCode::NOT_FOUND, ErrorCode::NotFound),
            Self::Database { code, .. } => {
                tracing::warn!(error = %self, "the preferences are unavailable");

                (StatusCode::SERVICE_UNAVAILABLE, *code)
            }
        };

        (
            status,
            Json(json!({ "code": code, "message": code.message() })),
        )
            .into_response()
    }
}
