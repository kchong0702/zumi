use rmcp::model::JsonObject;
use schemars::JsonSchema;
use serde::Deserialize;
use uuid::Uuid;

use crate::schedules::Change;

pub const TOOL_CALL_ID: &str = "idempotency-key";

pub const RUN_ID: &str = "run-id";

pub(crate) const TOOL_SCOPES: [(&str, &str); 5] = [
    ("web_search", "search"),
    ("create_schedule", "schedule"),
    ("list_schedules", "schedule"),
    ("update_schedule", "schedule"),
    ("delete_schedule", "schedule"),
];

#[derive(Deserialize, JsonSchema)]
pub(crate) struct WebSearchArgs {
    /// What to search for
    pub(crate) query: String,
    /// How many results to return; leave it out for the default
    pub(crate) count: Option<i64>,
}

#[derive(Deserialize, JsonSchema)]
pub(crate) struct ChangeArgs {
    /// The job's id, from `list_schedules`
    pub(crate) id: Uuid,
    #[serde(flatten)]
    pub(crate) change: Change,
}

#[derive(Deserialize, JsonSchema)]
pub(crate) struct DeleteArgs {
    /// The job's id, from `list_schedules`
    pub(crate) id: Uuid,
}

pub(crate) struct ToolCall {
    pub(crate) user_id: Uuid,
    pub(crate) id: String,
    pub(crate) tool: String,
    pub(crate) arguments: Option<JsonObject>,
}
