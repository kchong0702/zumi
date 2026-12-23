use std::time::Duration;

use reqwest::Url;
use secrecy::SecretString;
use serde::Deserialize;
use validator::Validate;

use super::validation::validate_positive;

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Sources {
    pub url: Url,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub bucket: String,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub region: String,
    #[serde(default)]
    pub access_key_id: String,
    #[serde(default)]
    pub secret_access_key: SecretString,
    #[validate(range(min = 1, message = "must be positive"))]
    pub max_bytes: usize,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub link_ttl: Duration,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub upload_timeout: Duration,
}
