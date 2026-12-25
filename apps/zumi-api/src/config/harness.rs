use reqwest::Url;
use serde::Deserialize;
use validator::Validate;

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct HarnessServer {
    pub url: Url,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub audience: String,
}
