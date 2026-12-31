use std::time::Duration;

use reqwest::Url;
use secrecy::SecretString;
use serde::Deserialize;
use validator::Validate;

use super::validation::{deserialize_non_empty_secret, validate_positive};

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct HindsightServer {
    pub url: Url,
    #[serde(deserialize_with = "deserialize_non_empty_secret")]
    pub api_key: SecretString,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub timeout: Duration,
}
