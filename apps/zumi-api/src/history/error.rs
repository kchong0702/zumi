use axum::{
    Json,
    extract::rejection::QueryRejection,
    http::{StatusCode, header::WWW_AUTHENTICATE},
    response::{IntoResponse, Response},
};
use keycloak_auth::ExchangeError;
use serde_json::json;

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

impl IntoResponse for Error {
    fn into_response(self) -> Response {
        if let Self::Exchange(error) = &self
            && error.token_invalid()
        {
            return (
                StatusCode::UNAUTHORIZED,
                [(WWW_AUTHENTICATE, "Bearer")],
                Json(json!({
                    "code": "unauthorized",
                    "message": "Your session has ended. Sign in again.",
                })),
            )
                .into_response();
        }
        let (status, code, message) = match self {
            Self::NotFound => (
                StatusCode::NOT_FOUND,
                "not_found",
                "There is no such agent or thread.",
            ),
            Self::Invalid => (
                StatusCode::UNPROCESSABLE_ENTITY,
                "invalid_request",
                "The query is not valid.",
            ),
            Self::Exchange(_) | Self::Harness(_) | Self::Refused(_) => {
                tracing::warn!(error = %self, "chat history is unavailable");
                (
                    StatusCode::BAD_GATEWAY,
                    "harness_unavailable",
                    "Chat history is unavailable right now. Try again.",
                )
            }
        };
        (status, Json(json!({ "code": code, "message": message }))).into_response()
    }
}
