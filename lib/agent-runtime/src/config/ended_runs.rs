use std::time::Duration;

use serde::Deserialize;
use validator::Validate;

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct EndedRuns {
    #[serde(with = "humantime_serde")]
    pub retry_after: Duration,
}
