use std::time::Duration;

use serde::Deserialize;
use validator::{Validate, ValidationError};

use super::validation::validate_positive;

fn validate_leases(leases: &Leases) -> Result<(), ValidationError> {
    let rule = if leases.dead_after < leases.heartbeat * 2 {
        "dead_after must be at least twice heartbeat"
    } else if leases.sweep_interval > leases.dead_after {
        "sweep_interval must be at most dead_after"
    } else if leases.cancel_grace < leases.heartbeat {
        "cancel_grace must be at least heartbeat"
    } else {
        return Ok(());
    };

    Err(ValidationError::new("leases").with_message(rule.into()))
}

#[derive(Clone, Copy, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
#[validate(schema(function = "validate_leases"))]
pub struct Leases {
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub heartbeat: Duration,
    #[serde(with = "humantime_serde")]
    pub dead_after: Duration,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub sweep_interval: Duration,
    #[validate(range(min = 1))]
    pub max_attempts: i32,
    #[validate(range(min = 1))]
    pub max_drains: i32,
    #[serde(with = "humantime_serde")]
    pub cancel_grace: Duration,
}
