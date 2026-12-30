use reqwest::StatusCode;

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("the storage call failed: {0}")]
    Unreachable(reqwest::Error),
    #[error("the storage answered {0}")]
    Refused(StatusCode),
}

impl From<reqwest::Error> for Error {
    fn from(error: reqwest::Error) -> Self {
        Self::Unreachable(error.without_url())
    }
}
