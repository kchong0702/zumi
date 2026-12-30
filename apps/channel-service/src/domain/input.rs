use serde::{Deserialize, Serialize};
use uuid::Uuid;

#[derive(Clone, Copy, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Mode {
    #[default]
    Normal,
    Research,
    DeepResearch,
}

pub(crate) struct UserMessage {
    pub(crate) thread_id: Uuid,
    pub(crate) mode: Mode,
    pub(crate) text: String,
}

pub(crate) enum RunAction {
    Cancel,
    Edit(Content),
    Delete,
    SendNow,
}
