use axum::{
    Json,
    extract::rejection::{JsonRejection, PathRejection},
    http::{StatusCode, header::WWW_AUTHENTICATE},
    response::{IntoResponse, Response},
};
use keycloak_auth::VerifyError;
use serde::Serialize;
use serde_json::{Value, json};

#[derive(Clone, Copy, Serialize)]
#[serde(rename_all = "snake_case")]
enum ErrorCode {
    InvalidRequest,
    InvalidGrant,
    Unauthorized,
    Forbidden,
    NotFound,
    SignInNeeded,
    RunEnded,
    AgentAccessEnded,
    KeycloakUnavailable,
    Unavailable,
}

impl ErrorCode {
    fn message(self) -> &'static str {
        match self {
            Self::InvalidRequest => "The request is not valid.",
            Self::InvalidGrant => "Keycloak refused the sign-in. Sign in again.",
            Self::Unauthorized => "Your session has ended. Sign in again.",
            Self::Forbidden => "Only the harness may do this.",
            Self::NotFound => "There is no such agent or run.",
            Self::SignInNeeded => "Sign in again so agents can act for you.",
            Self::RunEnded => "The run has ended.",
            Self::AgentAccessEnded => "Agents can no longer act for this user.",
            Self::KeycloakUnavailable => "Sign-in is unavailable right now. Try again.",
            Self::Unavailable => "The service is unavailable right now. Try again.",
        }
    }

    fn body(self) -> Json<Value> {
        Json(json!({ "code": self, "message": self.message() }))
    }
}

#[derive(Debug, thiserror::Error)]
pub(crate) enum KeycloakError {
    #[error("Keycloak refused with {status}: {error}")]
    Refused { status: StatusCode, error: String },
    #[error("Keycloak sent no refresh token")]
    NoRefreshToken,
    #[error("the Keycloak request failed: {0}")]
    Http(#[from] reqwest::Error),
}

impl KeycloakError {
    /// `refusal` when Keycloak refused the grant itself, as for a disabled user, revoked access or
    /// a scope the user never granted; this error otherwise.
    pub(crate) fn refused_as(self, refusal: Error) -> Error {
        match &self {
            Self::Refused { error, .. } if error == "invalid_grant" || error == "invalid_scope" => {
                refusal
            }
            _ => self.into(),
        }
    }
}

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("the request is invalid")]
    Invalid,
    #[error("Keycloak refused the sign-in code")]
    CodeRefused,
    #[error("no such app session")]
    Unauthorized,
    #[error("the caller's token was refused: {0}")]
    Caller(VerifyError),
    #[error("the caller is not the harness")]
    Forbidden,
    #[error("no such agent or run")]
    NotFound,
    #[error("the user has no offline token")]
    SignInNeeded,
    #[error("the run has ended")]
    RunEnded,
    #[error("the user's offline token no longer works")]
    AccessEnded,
    #[error("{0}")]
    Keycloak(#[from] KeycloakError),
    #[error("Keycloak's app token did not verify: {0}")]
    AppToken(VerifyError),
    #[error("could not encrypt the offline token")]
    Seal,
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

impl IntoResponse for Error {
    fn into_response(self) -> Response {
        let (status, code) = match self {
            Self::Caller(VerifyError::NotAClient) | Self::Forbidden => {
                (StatusCode::FORBIDDEN, ErrorCode::Forbidden)
            }
            Self::Caller(error) => return error.into_response(),
            Self::Unauthorized => {
                return (
                    StatusCode::UNAUTHORIZED,
                    [(WWW_AUTHENTICATE, r#"Bearer error="invalid_token""#)],
                    ErrorCode::Unauthorized.body(),
                )
                    .into_response();
            }
            Self::Invalid => (StatusCode::UNPROCESSABLE_ENTITY, ErrorCode::InvalidRequest),
            Self::CodeRefused => (StatusCode::UNAUTHORIZED, ErrorCode::InvalidGrant),
            Self::NotFound => (StatusCode::NOT_FOUND, ErrorCode::NotFound),
            Self::SignInNeeded => (StatusCode::CONFLICT, ErrorCode::SignInNeeded),
            Self::RunEnded => (StatusCode::CONFLICT, ErrorCode::RunEnded),
            Self::AccessEnded => (StatusCode::FORBIDDEN, ErrorCode::AgentAccessEnded),
            Self::Keycloak(_) | Self::AppToken(_) => {
                tracing::warn!(error = %self, "sign-in is unavailable");
                (StatusCode::BAD_GATEWAY, ErrorCode::KeycloakUnavailable)
            }
            Self::Seal | Self::Database(_) => {
                tracing::warn!(error = %self, "the auth module is unavailable");
                (StatusCode::SERVICE_UNAVAILABLE, ErrorCode::Unavailable)
            }
        };
        (status, code.body()).into_response()
    }
}
