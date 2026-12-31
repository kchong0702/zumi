use serde::{Deserialize, Serialize};

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct Settings {
    approvals: String,
    follow_up: String,
    capabilities_off: Vec<String>,
    always_allowed_tools: Vec<String>,
    daily_limit: f64,
}
