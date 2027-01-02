use serde::{Deserialize, Serialize};

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Level {
    New,
    Claimed,
    Known,
    Fading,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct Topic {
    topic: String,
    level: Level,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct Answer {
    question: u32,
    choice: u32,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct Mark {
    question: u32,
    right: bool,
    reason: String,
}
