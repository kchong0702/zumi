use reqwest::Url;
use serde::Deserialize;
use validator::Validate;

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Harness {
    pub url: Url,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub audience: String,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub agents: Vec<String>,
}
