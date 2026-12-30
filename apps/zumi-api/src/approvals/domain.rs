use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use uuid::Uuid;

use crate::mcp::Question;

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Status {
    Waiting,
    Allowed,
    Auto,
    Always,
    Denied,
    Replaced,
    Expired,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Approval {
    id: String,
    run_id: String,
    thread_id: Uuid,
    tool: String,
    args: Map<String, Value>,
    target: Option<Map<String, Value>>,
    reason: Option<String>,
    question: Option<Question>,
    can_always_allow: bool,
    status: Status,
}
