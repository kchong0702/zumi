use axum::{
    Json,
    extract::rejection::{JsonRejection, PathRejection},
    http::StatusCode,
    response::{IntoResponse, Response},
};
use rmcp::ErrorData;
use serde::Serialize;
use serde_json::json;

use crate::{auth, clients::harness};

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum ErrorCode {
    InvalidRequest,
    NotFound,
    JobChanged,
    TimePassed,
    SchedulesUnavailable,
}

impl ErrorCode {
    fn message(self) -> &'static str {
        match self {
            Self::InvalidRequest => "The request is not valid.",
            Self::NotFound => "There is no such job.",
            Self::JobChanged => "This job changed since you opened it, so nothing was saved.",
            Self::TimePassed => "That time has already passed. Pick a later one.",
            Self::SchedulesUnavailable => "Your schedule is unavailable right now. Try again.",
        }
    }
}

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("the request is invalid")]
    Invalid,
    #[error("there is no such job; list_schedules gives the ids")]
    NotFound,
    #[error("the job changed since the app read it")]
    Changed,
    #[error("task must have from 1 to {0} characters")]
    Task(usize),
    #[error("days must name at least one day of the week")]
    NoDays,
    #[error("day must be from 1 to 31")]
    DayOfMonth,
    #[error("timezone must be an IANA name, such as Europe/Paris")]
    Timezone,
    #[error("that date and time has already passed in the job's timezone; pick a later one")]
    Passed,
    #[error("the user already has {0} jobs, the most one user may have; delete one first")]
    Full(i64),
    #[error("{0}")]
    Auth(#[from] auth::Error),
    #[error("{0}")]
    Harness(#[from] harness::Error),
    #[error("the database failed: {0}")]
    Database(#[from] sqlx::Error),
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

impl From<Error> for ErrorData {
    fn from(error: Error) -> Self {
        match error {
            Error::Auth(_) | Error::Harness(_) | Error::Database(_) => {
                tracing::warn!(%error, "a schedule tool call failed");
                Self::internal_error("The schedule is unavailable. Try again.", None)
            }
            error => Self::invalid_params(error.to_string(), None),
        }
    }
}

impl IntoResponse for Error {
    fn into_response(self) -> Response {
        let (status, code) = match self {
            Self::NotFound => (StatusCode::NOT_FOUND, ErrorCode::NotFound),
            Self::Changed => (StatusCode::CONFLICT, ErrorCode::JobChanged),
            Self::Passed => (StatusCode::UNPROCESSABLE_ENTITY, ErrorCode::TimePassed),
            Self::Invalid
            | Self::Task(_)
            | Self::NoDays
            | Self::DayOfMonth
            | Self::Timezone
            | Self::Full(_) => (StatusCode::UNPROCESSABLE_ENTITY, ErrorCode::InvalidRequest),
            Self::Auth(_) | Self::Harness(_) | Self::Database(_) => {
                tracing::warn!(error = %self, "the schedule is unavailable");

                (
                    StatusCode::SERVICE_UNAVAILABLE,
                    ErrorCode::SchedulesUnavailable,
                )
            }
        };

        (
            status,
            Json(json!({ "code": code, "message": code.message() })),
        )
            .into_response()
    }
}
