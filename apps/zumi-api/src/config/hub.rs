use serde::Deserialize;
use validator::Validate;

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Hub {
    #[validate(length(min = 1, message = "must not be empty"))]
    pub audience: String,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub allowed_hosts: Vec<String>,
    #[validate(range(min = 1, message = "must be positive"))]
    pub max_tool_call_id_bytes: usize,
}
