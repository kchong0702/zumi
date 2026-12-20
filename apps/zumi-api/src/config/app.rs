use std::{net::IpAddr, num::NonZeroU16, time::Duration};

use serde::Deserialize;
use validator::Validate;

use super::validation::positive;

#[derive(Debug, Clone, Copy, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Environment {
    Dev,
    Staging,
    Prod,
}

impl Environment {
    /// The name `config.toml` uses for it.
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
    #[validate(custom(function = "positive"))]
    pub request_timeout: Duration,
    #[serde(with = "humantime_serde")]
    #[validate(custom(function = "positive"))]
    pub shutdown_timeout: Duration,
}
