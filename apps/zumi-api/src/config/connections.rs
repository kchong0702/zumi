use std::time::Duration;

use reqwest::Url;
use secrecy::SecretString;
use serde::Deserialize;
use validator::Validate;

use super::validation::validate_positive;

#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OAuthClient {
    #[serde(default)]
    pub client_id: String,
    #[serde(default)]
    pub client_secret: SecretString,
    pub authorize_url: Url,
    pub token_url: Url,
    pub revoke_url: Url,
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Connections {
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub timeout: Duration,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub tools_max_age: Duration,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub tools_retry_after: Duration,
    #[validate(range(min = 1, message = "must be positive"))]
    pub max_result_chars: usize,
    pub google: OAuthClient,
}
