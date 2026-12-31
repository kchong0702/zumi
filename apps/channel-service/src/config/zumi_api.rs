use std::time::Duration;

use serde::Deserialize;
use url::Url;
use validator::Validate;

use super::validation::validate_positive;

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct ZumiApiServer {
    pub url: Url,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub timeout: Duration,
}
