use keycloak_auth::ClientTokenError;
use reqwest::StatusCode;

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("could not get the channel service's client token: {0}")]
    Keycloak(#[from] ClientTokenError),
    #[error("the Zumi API answered {0}")]
    Refused(StatusCode),
    #[error("could not reach the Zumi API: {0}")]
    Http(#[from] reqwest::Error),
}
