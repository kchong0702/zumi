use serde::{Serialize, Serializer};

use crate::authorization::AuthorizationError;

#[derive(Debug, thiserror::Error)]
pub enum AuthError {
    #[error("{0}")]
    Authorization(#[from] AuthorizationError),
    #[error("a sign-in address is invalid: {0}")]
    Url(#[from] url::ParseError),
    #[error("the Zumi API did not answer: {0}")]
    Api(#[from] reqwest::Error),
    #[error("could not use the keychain: {0}")]
    Keychain(#[from] keyring::Error),
}

impl Serialize for AuthError {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        tracing::warn!(error = %self, "could not sign in, renew or sign out");

        serializer.serialize_str(match self {
            Self::Authorization(AuthorizationError::Cancelled) => "cancelled",
            Self::Authorization(AuthorizationError::TimedOut) => "timed_out",
            Self::Authorization(AuthorizationError::Browser(_)) => "browser",
            Self::Authorization(_) | Self::Url(_) => "refused",
            Self::Api(_) => "unavailable",
            Self::Keychain(_) => "keychain",
        })
    }
}
