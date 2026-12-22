use axum::{
    http::{StatusCode, header::WWW_AUTHENTICATE},
    response::{IntoResponse, Response},
};
use axum_keycloak_auth::error::AuthError;

#[derive(Debug, thiserror::Error)]
pub enum VerifyError {
    #[error("the Authorization header is missing or is not a bearer token")]
    MissingBearer,
    #[error("the token is not valid")]
    InvalidToken(#[from] AuthError),
    #[error("the token was not issued to a user")]
    NotAUser,
    #[error("the token was not issued to a service account")]
    NotAClient,
}

impl IntoResponse for VerifyError {
    fn into_response(self) -> Response {
        match self {
            Self::InvalidToken(error) => error.into_response(),
            Self::MissingBearer | Self::NotAUser | Self::NotAClient => {
                (StatusCode::UNAUTHORIZED, [(WWW_AUTHENTICATE, "Bearer")]).into_response()
            }
        }
    }
}
