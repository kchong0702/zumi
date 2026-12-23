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
    #[error("an address is invalid: {0}")]
    Url(#[from] url::ParseError),
    #[error("could not listen for the callback: {0}")]
    Listen(#[from] std::io::Error),
    #[error("could not open the browser: {0}")]
    Browser(#[from] tauri_plugin_opener::Error),
}
