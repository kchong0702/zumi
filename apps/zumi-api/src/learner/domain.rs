use serde::{Deserialize, Serialize};
use uuid::Uuid;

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
#[serde(rename_all = "lowercase")]
pub(crate) enum Given {
    Choice(u32),
    Text(String),
}

#[derive(Serialize, Deserialize)]
pub(crate) struct Answer {
    question: u32,
    #[serde(flatten)]
    given: Given,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct Mark {
    question: u32,
    right: bool,
    reason: String,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct MarkedAnswer {
    choice: Option<u32>,
    text: Option<String>,
    right: bool,
    reason: String,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct QuizQuestion {
    question: String,
    options: Vec<String>,
    answer: Option<MarkedAnswer>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Quiz {
    id: Uuid,
    run_id: String,
    topic: String,
    check: bool,
    questions: Vec<QuizQuestion>,
    level: Option<Level>,
}
