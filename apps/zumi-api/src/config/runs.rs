use std::time::Duration;

use serde::Deserialize;
use validator::Validate;

use super::validation::validate_positive;

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Runs {
    #[validate(length(min = 1, message = "must not be empty"))]
    pub harness_client_id: String,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub max_age: Duration,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub scopes: Vec<String>,
}
