use serde::{Serialize, Serializer};

/// Why signing in, renewing the session or signing out failed.
#[derive(Debug, thiserror::Error)]
pub enum AuthError {
    #[error("the sign-in was cancelled")]
    Cancelled,
    #[error("the browser did not come back in time")]
    TimedOut,
    #[error("the callback's state is not this sign-in's")]
    WrongState,
    #[error("the callback has no code")]
    NoCode,
    #[error("Keycloak refused the sign-in: {0}")]
    Refused(String),
    #[error("a sign-in address is invalid: {0}")]
    Url(#[from] url::ParseError),
    #[error("could not listen for the callback: {0}")]
    Listen(#[from] std::io::Error),
    #[error("could not open the browser: {0}")]
    Browser(#[from] tauri_plugin_opener::Error),
    #[error("the Zumi API did not answer: {0}")]
    Api(#[from] reqwest::Error),
    #[error("could not use the keychain: {0}")]
    Keychain(#[from] keyring::Error),
}

impl Serialize for AuthError {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        tracing::warn!(error = %self, "could not sign in, renew or sign out");

        serializer.serialize_str(match self {
            Self::Cancelled => "cancelled",
            Self::TimedOut => "timed_out",
            Self::WrongState | Self::NoCode | Self::Refused(_) | Self::Url(_) | Self::Listen(_) => {
                "refused"
            }
            Self::Browser(_) => "browser",
            Self::Api(_) => "unavailable",
            Self::Keychain(_) => "keychain",
        })
    }
}
