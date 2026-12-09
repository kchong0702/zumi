use axum::{
    http::header::WWW_AUTHENTICATE,
    response::{IntoResponse, Response},
};
use axum_keycloak_auth::error::{AuthError, InvalidServerUrlError, ValidationPolicyError};
use reqwest::StatusCode;

/// Why a [`Keycloak`](crate::Keycloak) could not be built.
#[derive(Debug, thiserror::Error)]
pub enum ConfigError {
    #[error("the Keycloak url cannot serve as a base url")]
    Url(#[from] InvalidServerUrlError),
    #[error("the validation policy is invalid")]
    Policy(#[from] ValidationPolicyError),
}

/// Why a token was not accepted as a user's.
#[derive(Debug, thiserror::Error)]
pub enum VerifyError {
    #[error("the Authorization header is missing or is not a bearer token")]
    MissingBearer,
    #[error("the token is not valid")]
    Invalid(#[from] AuthError),
    #[error("the token was not issued to a user")]
    NotAUser,
}

impl IntoResponse for VerifyError {
    fn into_response(self) -> Response {
        match self {
            Self::Invalid(error) => error.into_response(),
            Self::MissingBearer | Self::NotAUser => {
                (StatusCode::UNAUTHORIZED, [(WWW_AUTHENTICATE, "Bearer")]).into_response()
            }
        }
    }
}

/// Why Keycloak did not hand back an exchanged token.
#[derive(Debug, thiserror::Error)]
pub enum ExchangeError {
    #[error("Keycloak refused the exchange with {status}: {body}")]
    Refused { status: StatusCode, body: String },
    #[error("the exchange request failed")]
    Http(#[from] reqwest::Error),
}
