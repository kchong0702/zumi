use std::fmt;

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
#[serde(try_from = "String")]
pub(crate) struct ToolName(String);

impl TryFrom<String> for ToolName {
    type Error = &'static str;

    fn try_from(name: String) -> Result<Self, Self::Error> {
        if !name.is_empty()
            && name
                .chars()
                .all(|letter| letter.is_ascii_alphanumeric() || matches!(letter, '_' | '-'))
        {
            Ok(Self(name))
        } else {
            Err("a tool name has only letters, digits, _ and -")
        }
    }
}

impl fmt::Display for ToolName {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(&self.0)
    }
}

#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub(crate) enum ApprovalDecision {
    Allow,
    AlwaysAllow { tool: ToolName },
    Edit { args: Map<String, Value> },
    Deny,
}

pub(crate) enum Input {
    Message {
        mode: Mode,
        open_note: Option<String>,
        timezone: Option<String>,
        approval: Option<String>,
        content: Content,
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
    Edit(Content),
    Delete,
    SendNow,
}
