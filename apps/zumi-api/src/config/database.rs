use std::time::Duration;

use secrecy::SecretString;
use serde::Deserialize;
use validator::Validate;

use super::validation::{non_empty_secret, positive};

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Database {
    #[serde(deserialize_with = "non_empty_secret")]
    pub url: SecretString,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub schema_name: String,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "positive"))]
    pub acquire_timeout: Duration,
}
