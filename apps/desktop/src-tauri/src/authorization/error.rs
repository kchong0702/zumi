use serde::{Serialize, Serializer};

/// Why an authorization in the system browser gave no code.
#[derive(Debug, thiserror::Error)]
pub enum AuthorizationError {
    #[error("the authorization was cancelled")]
    Cancelled,
    #[error("the browser did not come back in time")]
    TimedOut,
    #[error("the callback's state is not this authorization's")]
    WrongState,
    #[error("the callback has no code")]
    NoCode,
    #[error("the provider refused: {0}")]
    Refused(String),
    #[error("the page to open is not https")]
    NotHttps,
    #[error("an address is invalid: {0}")]
    Url(#[from] url::ParseError),
    #[error("could not listen for the callback: {0}")]
    Listen(#[from] std::io::Error),
    #[error("could not open the browser: {0}")]
    Browser(#[from] tauri_plugin_opener::Error),
}

impl Serialize for AuthorizationError {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        tracing::warn!(error = %self, "could not connect an account");

        serializer.serialize_str(match self {
            Self::Cancelled => "cancelled",
            Self::TimedOut => "timed_out",
            Self::Refused(_) => "refused",
            Self::NotHttps => "not_https",
            Self::Browser(_) => "browser",
            Self::WrongState | Self::NoCode | Self::Url(_) | Self::Listen(_) => "failed",
        })
    }
}
