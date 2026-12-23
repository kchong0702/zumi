use std::{num::NonZeroUsize, time::Duration};

use serde::Deserialize;
use url::Url;
use validator::Validate;

use super::validation::validate_positive;

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Harness {
    pub url: Url,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub agent: String,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub audience: String,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub idle_timeout: Duration,
    pub max_event_bytes: NonZeroUsize,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub cancel_timeout: Duration,
}
