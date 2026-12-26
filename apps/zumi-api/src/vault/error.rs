#[derive(Debug, thiserror::Error)]
#[error("the secret could not be encrypted")]
pub(crate) struct SealError;
