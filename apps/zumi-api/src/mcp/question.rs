use std::collections::BTreeMap;

use rmcp::model::{ElicitRequestParams, InputRequest, InputRequiredResult, InputResponses};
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

#[derive(Serialize, Deserialize)]
struct Choice {
    value: String,
    label: String,
    kind: Kind,
}

#[derive(Serialize, Deserialize)]
pub(crate) struct Question {
    provider: String,
    title: String,
    message: String,
    choices: Vec<Choice>,
}

#[derive(Serialize, Deserialize)]
pub(super) struct Pending {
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
