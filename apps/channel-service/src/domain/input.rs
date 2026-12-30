use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

#[derive(Clone, Copy, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Mode {
    #[default]
    Normal,
    Research,
    DeepResearch,
}

#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub(crate) enum PlanDecision {
    Start,
    Edit { change: String },
    Discard,
}

#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub(crate) enum ApprovalDecision {
    Allow,
    AlwaysAllow,
    Edit { args: Map<String, Value> },
    Deny,
    Choose { choice: String },
}

pub(crate) enum Input {
    Message {
        mode: Mode,
        open_note: Option<String>,
        timezone: Option<String>,
        approval: Option<String>,
        text: String,
    },
    PlanDecision {
        interrupt_id: String,
        decision: PlanDecision,
    },
    ApprovalDecision {
        interrupt_id: String,
        decision: ApprovalDecision,
    },
}

pub(crate) enum RunAction {
    Cancel,
    Edit(String),
    Delete,
    SendNow,
}
