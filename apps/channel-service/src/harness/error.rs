use reqwest::StatusCode;

#[derive(Debug, thiserror::Error)]
#[error("an event id must not be negative")]
pub(crate) struct NegativeEventId;

#[derive(Debug, thiserror::Error)]
pub(crate) enum Error {
    #[error("the harness answered {status}: {message}")]
    Refused { status: StatusCode, message: String },
    #[error("could not reach the harness: {0}")]
    Http(#[from] reqwest::Error),
    #[error("the run's stream failed: {0}")]
    Stream(sse_stream::Error),
    #[error("the harness sent an event that can't be read: {0}")]
    Malformed(&'static str),
}

impl From<sse_stream::Error> for Error {
    fn from(error: sse_stream::Error) -> Self {
        match error {
            sse_stream::Error::Body(_) => Self::Stream(error),
            _ => Self::Malformed("an event is not UTF-8"),
        }
    }
}
