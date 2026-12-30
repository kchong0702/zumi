use std::collections::BTreeMap;

use rmcp::model::{
    CallToolResult, ContentBlock, ElicitRequestParams, InputRequest, InputRequiredResult,
    InputResponses, JsonObject, ResourceContents, Tool,
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

#[derive(Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Kind {
    Once,
    Always,
    Deny,
}

impl From<&str> for Kind {
    fn from(value: &str) -> Self {
        match value {
            "ALLOW_ONCE" => Self::Once,
            _ if value.starts_with("ALLOW_") => Self::Always,
            _ => Self::Deny,
        }
    }
}

#[derive(Clone, Serialize, Deserialize)]
struct Choice {
    value: String,
    label: String,
    kind: Kind,
}

#[derive(Clone, Serialize, Deserialize)]
pub(crate) struct Question {
    provider: String,
    title: String,
    message: String,
    choices: Vec<Choice>,
}

#[derive(Clone, Serialize, Deserialize)]
pub(crate) struct Pending {
    pub(super) question: Question,
    request: String,
    property: String,
    pub(super) state: Option<String>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Select {
    #[serde(default)]
    title: String,
    #[serde(rename = "enum")]
    values: Vec<String>,
    #[serde(default)]
    enum_names: Vec<String>,
}

impl Pending {
    pub(super) fn read(provider: String, asked: InputRequiredResult) -> Option<Self> {
        let mut requests = asked.input_requests?.into_iter();

        let (Some((request, InputRequest::Elicitation(form))), None) =
            (requests.next(), requests.next())
        else {
            return None;
        };

        let ElicitRequestParams::FormElicitationParams {
            message,
            requested_schema,
            ..
        } = form.params
        else {
            return None;
        };

        let mut properties: BTreeMap<String, Value> = serde_json::from_value(
            serde_json::to_value(requested_schema)
                .ok()?
                .get_mut("properties")?
                .take(),
        )
        .ok()?;

        let (property, select) = properties.pop_first()?;

        if !properties.is_empty() {
            return None;
        }

        let select: Select = serde_json::from_value(select).ok()?;

        let choices = select
            .values
            .into_iter()
            .enumerate()
            .map(|(place, value)| Choice {
                label: select.enum_names.get(place).unwrap_or(&value).clone(),
                kind: Kind::from(value.as_str()),
                value,
            })
            .collect();

        Some(Self {
            question: Question {
                provider,
                title: select.title,
                message,
                choices,
            },
            request,
            property,
            state: asked.request_state,
        })
    }

    pub(super) fn offers(&self, choice: &str) -> bool {
        self.question
            .choices
            .iter()
            .any(|offered| offered.value == choice)
    }

    pub(super) fn answered(&self, choice: &str) -> InputResponses {
        InputResponses::from([(
            self.request.clone(),
            json!({ "action": "accept", "content": { &self.property: choice } }),
        )])
    }
}

pub(super) fn readable(result: &CallToolResult) -> String {
    let texts: Vec<&str> = result
        .content
        .iter()
        .filter_map(|block| match block {
            ContentBlock::Text(text) => Some(text.text.as_str()),
            ContentBlock::Resource(resource) => match &resource.resource {
                ResourceContents::TextResourceContents { text, .. } => Some(text.as_str()),
                _ => None,
            },
            _ => None,
        })
        .collect();

    if !texts.is_empty() {
        return texts.join("\n");
    }

    result
        .structured_content
        .as_ref()
        .map_or_else(|| "The answer has no text.".to_owned(), ToString::to_string)
}

pub(super) fn writes(tool: &Tool) -> bool {
    tool.annotations
        .as_ref()
        .is_some_and(|annotations| annotations.read_only_hint == Some(false))
}

pub(super) fn narrowed(schema: &JsonObject, arguments: &[String]) -> JsonObject {
    let mut schema = schema.clone();

    if let Some(Value::Object(properties)) = schema.get_mut("properties") {
        properties.retain(|name, _| arguments.contains(name));
    }

    schema
}

pub(super) fn asked(provider: &str, pending: &Pending) -> CallToolResult {
    let mut result = CallToolResult::success(vec![ContentBlock::text(
        "This waits for the user's answer.",
    )]);

    result.structured_content = Some(json!({ "provider": provider, "question": pending.question }));

    result
}

pub(super) fn problem(text: String) -> CallToolResult {
    CallToolResult::error(vec![ContentBlock::text(text)])
}

pub(super) fn reconnect(item: &str) -> CallToolResult {
    problem(format!(
        "Zumi can no longer use {item}. The user must reconnect it on the Skills & MCP page."
    ))
}

pub(super) fn unknown(item: &str) -> CallToolResult {
    problem(format!(
        "{item} didn't answer, so this may or may not have been done. Don't do it again. Ask the \
         user to check in {item}."
    ))
}
