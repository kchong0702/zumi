use std::{path::PathBuf, time::Duration};

use async_nats::ServerAddr;
use serde::Deserialize;
use validator::Validate;

use super::validation::{deserialize_optional, validate_positive};

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct NatsServer {
    #[serde(deserialize_with = "deserialize_optional")]
    pub url: Option<ServerAddr>,
    #[serde(deserialize_with = "deserialize_optional")]
    pub credentials: Option<PathBuf>,
    #[validate(length(min = 1, message = "must not be empty"))]
    pub runs_started_stream: String,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub retry_every: Duration,
}
