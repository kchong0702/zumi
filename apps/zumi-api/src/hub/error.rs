use rmcp::ErrorData;

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("count must be from 1 to {0}")]
    Count(u8),
    #[error("the call carries no verified user")]
    NoUser,
    #[error("could not encode the results: {0}")]
    Encode(#[from] serde_json::Error),
}

impl From<Error> for ErrorData {
    fn from(error: Error) -> Self {
        match error {
            Error::Count(_) => Self::invalid_params(error.to_string(), None),
            Error::NoUser | Error::Encode(_) => {
                tracing::warn!(%error, "a hub tool call failed");
                Self::internal_error("The hub could not run the tool. Try again.", None)
            }
        }
    }
}
