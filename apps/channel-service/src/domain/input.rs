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
    Choose { choice: String },
}

#[derive(Serialize, Deserialize)]
#[serde(try_from = "String")]
pub(crate) struct Sha256(String);

impl TryFrom<String> for Sha256 {
    type Error = &'static str;

    fn try_from(value: String) -> Result<Self, Self::Error> {
        if value.len() == 64
            && value
                .chars()
                .all(|letter| matches!(letter, '0'..='9' | 'a'..='f'))
        {
            Ok(Self(value))
        } else {
            Err("a file's value is its lowercase hex SHA-256")
        }
    }
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Provider {
    Zumi,
}

#[derive(Serialize, Deserialize)]
#[serde(
    tag = "type",
    rename_all = "snake_case",
    rename_all_fields = "camelCase"
)]
pub(crate) enum Source {
    File {
        value: Sha256,
        provider: Provider,
        mime_type: String,
    },
}

#[derive(Serialize, Deserialize)]
pub(crate) struct FileMetadata {
    filename: String,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct FilePart {
    source: Source,
    metadata: FileMetadata,
}

#[derive(Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub(crate) enum ContentPart {
    Text { text: String },
    Image(FilePart),
    Audio(FilePart),
    Video(FilePart),
    Document(FilePart),
}

#[derive(Serialize, Deserialize)]
#[serde(try_from = "Vec<ContentPart>")]
pub(crate) struct Content(Vec<ContentPart>);

impl TryFrom<Vec<ContentPart>> for Content {
    type Error = &'static str;

    fn try_from(parts: Vec<ContentPart>) -> Result<Self, Self::Error> {
        if parts.is_empty() {
            return Err("a message has at least one part");
        }

        for part in &parts {
            match part {
                ContentPart::Text { text } if text.trim().is_empty() => {
                    return Err("a text part must not be empty");
                }
                ContentPart::Audio(_) | ContentPart::Video(_) => {
                    return Err("audio and video can't be sent yet");
                }
                _ => {}
            }
        }

        Ok(Self(parts))
    }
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
