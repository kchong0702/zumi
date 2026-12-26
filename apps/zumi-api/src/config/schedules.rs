use std::time::Duration;

use serde::Deserialize;
use validator::Validate;

use super::validation::validate_positive;

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Schedules {
    #[validate(range(min = 1, message = "must be positive"))]
    pub max_per_user: i64,
    #[validate(range(min = 1, message = "must be positive"))]
    pub max_task_chars: usize,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub check_every: Duration,
    #[validate(range(min = 1, message = "must be positive"))]
    pub start_attempts: i32,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub retry_every: Duration,
}
