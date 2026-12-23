mod app;
mod database;
mod harness;
mod observability;
mod relay;
mod validation;
mod websocket;

use anyhow::Context;
use figment::{
    Figment,
    providers::{Env, Format, Toml},
};
use serde::Deserialize;
use validator::Validate;

pub use app::{App, Environment};
pub use database::Database;
pub use harness::Harness;
pub use observability::{LogFormat, Observability};
pub use relay::Relay;
pub use websocket::WebSocket;

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Config {
    #[validate(nested)]
    pub app: App,
    #[validate(nested)]
    pub observability: Observability,
    #[validate(nested)]
    pub database: Database,
    #[validate(nested)]
    pub auth: keycloak_auth::Config,
    #[validate(nested)]
    pub harness: Harness,
    #[validate(nested)]
    pub relay: Relay,
    #[validate(nested)]
    pub websocket: WebSocket,
}

impl Config {
    pub fn load() -> anyhow::Result<Self> {
        let config: Self = Figment::new()
            .merge(Toml::file_exact("config.toml"))
            .merge(Env::prefixed("ZUMI_CHANNEL_").split("__"))
            .extract()
            .context("failed to load the configuration")?;
        config.validate().context("invalid configuration")?;
        Ok(config)
    }
}
