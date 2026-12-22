use axum::{
    http::{StatusCode, header::WWW_AUTHENTICATE},
    response::{IntoResponse, Response},
};
use axum_keycloak_auth::error::{AuthError, InvalidServerUrlError, ValidationPolicyError};
use serde::Deserialize;

#[derive(Debug, thiserror::Error)]
pub enum ConfigError {
    #[error("the Keycloak url cannot serve as a base url")]
    Url(#[from] InvalidServerUrlError),
    #[error("the validation policy is invalid")]
    Policy(#[from] ValidationPolicyError),
}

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

#[derive(Debug, thiserror::Error)]
pub enum ExchangeError {
    #[error("Keycloak refused the exchange with {status}: {body}")]
    Refused { status: StatusCode, body: String },
    #[error("the exchange request failed")]
    Http(#[from] reqwest::Error),
}

impl ExchangeError {
    #[must_use]
    pub fn token_invalid(&self) -> bool {
        #[derive(Deserialize)]
        struct Refusal<'a> {
            error: &'a str,
            error_description: Option<&'a str>,
        }

        let Self::Refused {
            status: StatusCode::BAD_REQUEST,
            body,
        } = self
        else {
            return false;
        };
        serde_json::from_str::<Refusal>(body).is_ok_and(|refusal| {
            refusal.error == "invalid_request" && refusal.error_description == Some("Invalid token")
        })
    }
}
