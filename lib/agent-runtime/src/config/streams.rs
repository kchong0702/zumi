use std::time::Duration;

use serde::Deserialize;
use validator::Validate;

use super::validation::validate_positive;

#[derive(Clone, Copy, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Streams {
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub poll_interval: Duration,
    #[validate(range(min = 1))]
    pub batch_size: usize,
    #[validate(range(min = 1))]
    pub batch_bytes: usize,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub batch_linger: Duration,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub events_retention: Duration,
}
