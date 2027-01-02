use axum::http::StatusCode;
use axum_keycloak_auth::error::{InvalidServerUrlError, ValidationPolicyError};

#[derive(Debug, thiserror::Error)]
pub enum ConfigError {
    #[error("the Keycloak url cannot serve as a base url")]
    Url(#[from] InvalidServerUrlError),
    #[error("the validation policy is invalid")]
    Policy(#[from] ValidationPolicyError),
}

#[derive(Debug, thiserror::Error)]
pub enum ExchangeError {
    #[error("Keycloak no longer accepts the user's token")]
    InvalidToken,
    #[error("Keycloak refused the exchange with {status}: {body}")]
    Refused { status: StatusCode, body: String },
    #[error("the exchange request failed")]
    Http(#[from] reqwest::Error),
}

#[derive(Debug, thiserror::Error)]
pub enum ClientTokenError {
    #[error("Keycloak refused the client credentials with {status}: {body}")]
    Refused { status: StatusCode, body: String },
    #[error("the client credentials request failed")]
    Http(#[from] reqwest::Error),
}
