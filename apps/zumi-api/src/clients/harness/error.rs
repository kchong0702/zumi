use axum::{
    Json,
    extract::rejection::{JsonRejection, PathRejection, QueryRejection},
    http::{
        HeaderValue, StatusCode,
        header::{RETRY_AFTER, WWW_AUTHENTICATE},
    },
    response::{IntoResponse, Response},
};
use keycloak_auth::ExchangeError;
use serde::Serialize;
use serde_json::{Value, json};

#[derive(Clone, Copy, Debug, Serialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum ErrorCode {
    Unauthorized,
    NotFound,
    InvalidRequest,
    HarnessUnavailable,
    ResearchNotLoaded,
    SettingsNotLoaded,
    SettingsNotApplied,
    TopicsNotLoaded,
    QuizzesNotLoaded,
    AlreadyAnswered,
    DailyLimitReached,
    AnswersNotRecorded,
    ExperimentsNotLoaded,
    ExperimentNotRun,
    TooManyRuns,
    ResultEdited,
    NoteNotChanged,
    NoteSourcesNotLoaded,
    ApprovalsNotLoaded,
    AlwaysAllowedNotChanged,
    UsageNotLoaded,
}

impl ErrorCode {
    fn message(self) -> &'static str {
        match self {
            Self::Unauthorized => "Your session has ended. Sign in again.",
            Self::NotFound => "There is no such thread, quiz, experiment or note.",
            Self::InvalidRequest => "The request is not valid.",
            Self::HarnessUnavailable => "Chat history is unavailable right now. Try again.",
            Self::ResearchNotLoaded => "Unable to load your research right now. Try again.",
            Self::SettingsNotLoaded => "Unable to load your settings right now. Try again.",
            Self::SettingsNotApplied => "Unable to apply your settings right now. Try again.",
            Self::TopicsNotLoaded => "Unable to load what you know right now. Try again.",
            Self::QuizzesNotLoaded => "Unable to load your quizzes right now. Try again.",
            Self::AlreadyAnswered => "You already answered this question.",
            Self::DailyLimitReached => {
                "You've reached your daily limit. You can raise it in Usage, or carry on after it resets."
            }
            Self::AnswersNotRecorded => "Unable to record your answer right now. Try again.",
            Self::ExperimentsNotLoaded => "Unable to load your experiments right now. Try again.",
            Self::ExperimentNotRun => "Unable to run this experiment right now. Try again.",
            Self::TooManyRuns => "Other experiments are still running. Try again in a moment.",
            Self::ResultEdited => "You changed this result in the note, so it was left as it is.",
            Self::NoteNotChanged => "Unable to change the note right now. Try again.",
            Self::NoteSourcesNotLoaded => {
                "Unable to load this note's sources right now. Try again."
            }
            Self::ApprovalsNotLoaded => "Unable to load what needs your OK right now. Try again.",
            Self::AlwaysAllowedNotChanged => "Unable to turn this off right now. Try again.",
            Self::UsageNotLoaded => "Unable to load your usage right now. Try again.",
        }
    }

    fn body(self) -> Json<Value> {
        Json(json!({ "code": self, "message": self.message() }))
    }
}

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("no such thread, quiz, experiment or note")]
    NotFound,
    #[error("the request is invalid")]
    Invalid,
    #[error("the quiz is already answered")]
    AlreadyAnswered,
    #[error("the user reached their daily limit")]
    DailyLimitReached,
    #[error("the user changed the result in the note")]
    ResultEdited,
    #[error("as many experiments run as may")]
    Busy(Option<HeaderValue>),
    #[error("could not exchange the app's token: {0}")]
    Exchange(#[from] ExchangeError),
    #[error("the harness call failed: {0}")]
    Harness(#[from] reqwest::Error),
    #[error("the harness answered {0}")]
    Refused(StatusCode),
    #[error("{error}")]
    Unavailable { error: Box<Error>, code: ErrorCode },
}

impl Error {
    pub(crate) fn loading_research(self) -> Self {
        Self::Unavailable {
            error: Box::new(self),
            code: ErrorCode::ResearchNotLoaded,
        }
    }

    pub(crate) fn loading_settings(self) -> Self {
        Self::Unavailable {
            error: Box::new(self),
            code: ErrorCode::SettingsNotLoaded,
        }
    }

    pub(crate) fn applying_settings(self) -> Self {
        Self::Unavailable {
            error: Box::new(self),
            code: ErrorCode::SettingsNotApplied,
        }
    }

    pub(crate) fn loading_topics(self) -> Self {
        Self::Unavailable {
            error: Box::new(self),
            code: ErrorCode::TopicsNotLoaded,
        }
    }

    pub(crate) fn loading_quizzes(self) -> Self {
        Self::Unavailable {
            error: Box::new(self),
            code: ErrorCode::QuizzesNotLoaded,
        }
    }

    pub(crate) fn recording_answers(self) -> Self {
        match self {
            Self::Refused(StatusCode::CONFLICT) => Self::AlreadyAnswered,
            Self::Refused(StatusCode::PAYMENT_REQUIRED) => Self::DailyLimitReached,
            error => Self::Unavailable {
                error: Box::new(error),
                code: ErrorCode::AnswersNotRecorded,
            },
        }
    }

    pub(crate) fn loading_experiments(self) -> Self {
        Self::Unavailable {
            error: Box::new(self),
            code: ErrorCode::ExperimentsNotLoaded,
        }
    }

    pub(crate) fn running_experiment(self) -> Self {
        match self {
            Self::Refused(StatusCode::PAYMENT_REQUIRED) => Self::DailyLimitReached,
            error => Self::Unavailable {
                error: Box::new(error),
                code: ErrorCode::ExperimentNotRun,
            },
        }
    }

    pub(crate) fn changing_note(self) -> Self {
        match self {
            Self::Refused(StatusCode::CONFLICT) => Self::ResultEdited,
            error => Self::Unavailable {
                error: Box::new(error),
                code: ErrorCode::NoteNotChanged,
            },
        }
    }

    pub(crate) fn loading_note_sources(self) -> Self {
        Self::Unavailable {
            error: Box::new(self),
            code: ErrorCode::NoteSourcesNotLoaded,
        }
    }

    pub(crate) fn loading_approvals(self) -> Self {
        Self::Unavailable {
            error: Box::new(self),
            code: ErrorCode::ApprovalsNotLoaded,
        }
    }

    pub(crate) fn changing_always_allowed(self) -> Self {
        Self::Unavailable {
            error: Box::new(self),
            code: ErrorCode::AlwaysAllowedNotChanged,
        }
    }

    pub(crate) fn loading_usage(self) -> Self {
        Self::Unavailable {
            error: Box::new(self),
            code: ErrorCode::UsageNotLoaded,
        }
    }
}

impl From<QueryRejection> for Error {
    fn from(_: QueryRejection) -> Self {
        Self::Invalid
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
        let (error, unavailable) = match self {
            Self::Unavailable { error, code } => (*error, code),
            error => (error, ErrorCode::HarnessUnavailable),
        };

        let (status, code) = match &error {
            Self::Exchange(ExchangeError::InvalidToken) => {
                tracing::info!("the user's session has ended");

                return (
                    StatusCode::UNAUTHORIZED,
                    [(WWW_AUTHENTICATE, r#"Bearer error="invalid_token""#)],
                    ErrorCode::Unauthorized.body(),
                )
                    .into_response();
            }
            Self::Busy(retry_after) => {
                return (
                    StatusCode::TOO_MANY_REQUESTS,
                    retry_after.clone().map(|after| [(RETRY_AFTER, after)]),
                    ErrorCode::TooManyRuns.body(),
                )
                    .into_response();
            }
            Self::NotFound => (StatusCode::NOT_FOUND, ErrorCode::NotFound),
            Self::AlreadyAnswered => (StatusCode::CONFLICT, ErrorCode::AlreadyAnswered),
            Self::DailyLimitReached => (StatusCode::PAYMENT_REQUIRED, ErrorCode::DailyLimitReached),
            Self::ResultEdited => (StatusCode::CONFLICT, ErrorCode::ResultEdited),
            Self::Invalid => (StatusCode::UNPROCESSABLE_ENTITY, ErrorCode::InvalidRequest),
            Self::Exchange(_) | Self::Harness(_) | Self::Refused(_) | Self::Unavailable { .. } => {
                tracing::warn!(%error, "the harness is unavailable");
                (StatusCode::BAD_GATEWAY, unavailable)
            }
        };

        (status, code.body()).into_response()
    }
}
