use axum::{
    http::header::WWW_AUTHENTICATE,
    response::{IntoResponse, Response},
};
use axum_keycloak_auth::error::{AuthError, InvalidServerUrlError, ValidationPolicyError};
use reqwest::StatusCode;
use serde::Deserialize;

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
    #[error("the token was not issued to a service account")]
    NotAClient,
}

impl IntoResponse for VerifyError {
    fn into_response(self) -> Response {
        match self {
            Self::Invalid(error) => error.into_response(),
            Self::MissingBearer | Self::NotAUser | Self::NotAClient => {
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

#[derive(Deserialize)]
struct Refusal {
    error: String,
    error_description: Option<String>,
}

impl ExchangeError {
    /// Whether Keycloak refused because the user's token is no longer valid, as it is after
    /// the user signs out. Keycloak sends `invalid_request` for this and for a misconfigured
    /// exchange alike, so the description tells them apart.
    #[must_use]
    pub fn token_invalid(&self) -> bool {
        let Self::Refused { status, body } = self else {
            return false;
        };
        let Ok(refusal) = serde_json::from_str::<Refusal>(body) else {
            return false;
        };
        *status == StatusCode::BAD_REQUEST
            && refusal.error == "invalid_request"
            && refusal.error_description.as_deref() == Some("Invalid token")
    }
}
