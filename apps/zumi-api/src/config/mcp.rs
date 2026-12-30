use serde::Deserialize;
use validator::Validate;

#[derive(Debug, Clone, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Mcp {
    #[validate(length(min = 1, message = "must not be empty"))]
    pub audience: String,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub allowed_hosts: Vec<String>,
}
