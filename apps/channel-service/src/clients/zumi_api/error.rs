use reqwest::StatusCode;

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("Keycloak refused the channel service's client credentials with {0}")]
    Keycloak(StatusCode),
    #[error("the Zumi API answered {0}")]
    Refused(StatusCode),
    #[error("could not reach Keycloak or the Zumi API: {0}")]
    Http(#[from] reqwest::Error),
}
