use std::{net::IpAddr, num::NonZeroU16, time::Duration};

use serde::Deserialize;
use validator::Validate;

use super::validation::validate_positive;

#[derive(Debug, Clone, Copy, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Environment {
    Dev,
    Staging,
    Prod,
}

impl Environment {
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Dev => "dev",
            Self::Staging => "staging",
            Self::Prod => "prod",
        }
    }
}

#[derive(Debug, Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct App {
    pub env: Environment,
    pub host: IpAddr,
    pub port: NonZeroU16,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub request_timeout: Duration,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub client_timeout: Duration,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "validate_positive"))]
    pub shutdown_timeout: Duration,
}
