use std::{num::NonZeroUsize, time::Duration};

use serde::Deserialize;
use validator::{Validate, ValidationError};

use super::validation::positive;

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
#[validate(schema(function = "pings_after_a_write_can_time_out"))]
pub struct WebSocket {
    #[validate(length(min = 1, message = "must not be empty"))]
    pub allowed_origins: Vec<String>,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "positive"))]
    pub auth_timeout: Duration,
    pub send_buffer: NonZeroUsize,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "positive"))]
    pub write_timeout: Duration,
    #[serde(with = "humantime_serde")]
    pub ping_interval: Duration,
    pub max_unauthenticated: NonZeroUsize,
}

fn pings_after_a_write_can_time_out(websocket: &WebSocket) -> Result<(), ValidationError> {
    if websocket.ping_interval <= websocket.write_timeout {
        return Err(ValidationError::new("ping_interval")
            .with_message("ping_interval must be longer than write_timeout".into()));
    }
    Ok(())
}
