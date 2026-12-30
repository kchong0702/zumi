use std::time::Duration;

use reqwest::Url;
use secrecy::SecretString;
use serde::Deserialize;
use validator::Validate;

use super::validation::validate_positive;

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct GiteaServer {
    pub url: Url,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub username: String,
    #[serde(default)]
    pub password: SecretString,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub token_ttl: Duration,
}
