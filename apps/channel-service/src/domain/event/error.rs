#[derive(Debug, thiserror::Error)]
#[error("an event id must not be negative")]
pub(crate) struct NegativeEventId;

#[derive(Debug, thiserror::Error)]
#[error("{0}")]
pub(crate) struct MalformedEvent(pub(crate) &'static str);
