#[derive(Debug, thiserror::Error)]
#[error("only a running run can finish, and only into a terminal status")]
pub(crate) struct InvalidTransition;
