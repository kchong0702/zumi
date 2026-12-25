use std::time::Duration;

use serde::Deserialize;
use validator::{Validate, ValidationError};

use super::validation::validate_positive;

fn validate_relay(relay: &Relay) -> Result<(), ValidationError> {
    if relay.reconnect_max < relay.reconnect_initial {
        return Err(ValidationError::new("reconnect_max")
            .with_message("reconnect_max must not be shorter than reconnect_initial".into()));
    }

    if relay.give_up_after <= relay.reconnect_initial {
        return Err(ValidationError::new("give_up_after")
            .with_message("give_up_after must be longer than reconnect_initial".into()));
    }

    Ok(())
}

#[derive(Debug, Clone, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
#[validate(schema(function = "validate_relay"))]
pub struct Relay {
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub reconnect_initial: Duration,
    #[serde(with = "humantime_serde")]
    pub reconnect_max: Duration,
    #[serde(with = "humantime_serde")]
    pub give_up_after: Duration,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub persist_interval: Duration,
}
