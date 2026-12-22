use axum_keycloak_auth::error::{InvalidServerUrlError, ValidationPolicyError};

#[derive(Debug, thiserror::Error)]
pub enum ConfigError {
    #[error("the Keycloak url cannot serve as a base url")]
    Url(#[from] InvalidServerUrlError),
    #[error("the validation policy is invalid")]
    Policy(#[from] ValidationPolicyError),
}
