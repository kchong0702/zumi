use rmcp::model::JsonObject;
use schemars::JsonSchema;
use serde::Deserialize;
use uuid::Uuid;

/// The header that carries the caller's id for a tool call, so a repeated call returns the
/// stored result.
pub const TOOL_CALL_ID: &str = "idempotency-key";

/// The header that names the run a MCP call belongs to.
pub const RUN_ID: &str = "run-id";

pub(crate) const TOOL_SCOPES: [(&str, &str); 1] = [("web_search", "search")];

#[derive(Deserialize, JsonSchema)]
pub(crate) struct WebSearchArgs {
    /// What to search for
    pub(crate) query: String,
    /// How many results to return; leave it out for the default
    pub(crate) count: Option<i64>,
}

pub(crate) struct ToolCall {
    pub(crate) user_id: Uuid,
    pub(crate) id: String,
    pub(crate) tool: String,
    pub(crate) arguments: Option<JsonObject>,
}
