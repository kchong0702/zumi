use std::time::Duration;

use reqwest::Url;
use serde::Deserialize;
use validator::Validate;

use super::validation::validate_positive;

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct HarnessServer {
    pub url: Url,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub audience: String,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub answer_timeout: Duration,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub run_timeout: Duration,
}
