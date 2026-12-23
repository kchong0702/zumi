use std::time::Duration;

use secrecy::SecretString;
use serde::Deserialize;
use validator::Validate;

use super::validation::{deserialize_non_empty_secret, validate_positive};

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Database {
    #[serde(deserialize_with = "deserialize_non_empty_secret")]
    pub url: SecretString,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub schema_name: String,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub acquire_timeout: Duration,
}
