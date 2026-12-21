use axum::{
    Json,
    extract::rejection::{JsonRejection, PathRejection, QueryRejection},
    http::{StatusCode, header::WWW_AUTHENTICATE},
    response::{IntoResponse, Response},
};
use keycloak_auth::ExchangeError;
use serde::Serialize;
use serde_json::{Value, json};

#[derive(Clone, Copy, Serialize)]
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
            Self::NotFound => "There is no such thread.",
            Self::InvalidRequest => "The request is not valid.",
            Self::HarnessUnavailable => "The harness is unavailable right now. Try again.",
        }
    }

    fn body(self) -> Json<Value> {
        Json(json!({ "code": self, "message": self.message() }))
    }
}

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("no such thread")]
    NotFound,
    #[error("the request is invalid")]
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
            Self::Exchange(ExchangeError::InvalidToken) => {
                tracing::info!("the user's session has ended");

                return (
                    StatusCode::UNAUTHORIZED,
                    [(WWW_AUTHENTICATE, r#"Bearer error="invalid_token""#)],
                    ErrorCode::Unauthorized.body(),
                )
                    .into_response();
            }
            Self::NotFound => (StatusCode::NOT_FOUND, ErrorCode::NotFound),
            Self::Invalid => (StatusCode::UNPROCESSABLE_ENTITY, ErrorCode::InvalidRequest),
            Self::Exchange(_) | Self::Harness(_) | Self::Refused(_) => {
                tracing::warn!(error = %self, "chat history is unavailable");
                (StatusCode::BAD_GATEWAY, ErrorCode::HarnessUnavailable)
            }
        };

        (status, code.body()).into_response()
    }
}
