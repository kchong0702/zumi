use std::time::Duration;

use keycloak_auth::User;
use rmcp::model::{CallToolResult, JsonObject};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::schedules::Change;

use super::connected::Pending;

pub const DISABLED_LOG_TARGETS: &[&str] = &["rmcp::transport::worker"];
pub const TOOL_CALL_ID: &str = "idempotency-key";

pub const RUN_ID: &str = "run-id";

pub const CHOICE: &str = "choice";

pub(crate) const CALLS_KEPT_FOR: Duration = Duration::from_hours(7 * 24);

pub(crate) const TOOL_SCOPES: [(&str, &str); 5] = [
    ("web_search", "search"),
    ("create_schedule", "schedule"),
    ("list_schedules", "schedule"),
    ("update_schedule", "schedule"),
    ("delete_schedule", "schedule"),
];

pub(crate) const CONNECTED_SCOPE: &str = "connections";

pub(crate) fn grants(user: &User, scope: &str) -> bool {
    user.scopes.iter().any(|granted| granted == scope)
}

pub(crate) fn may_use(user: &User, tool: &str) -> bool {
    TOOL_SCOPES
        .iter()
        .any(|(name, scope)| tool == *name && grants(user, scope))
}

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
    pub(crate) arguments: JsonObject,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(crate) enum Response {
    Asked(Pending),
    Finished(CallToolResult),
}

pub(crate) struct Kept {
    pub(crate) same_call: bool,
    pub(crate) response: Option<Response>,
}
