mod app;
mod database;
mod harness;
mod hub;
mod observability;
mod runs;
mod search;
mod sign_in;
mod validation;

use anyhow::Context;
use figment::{
    Figment,
    providers::{Env, Format, Toml},
};
use serde::Deserialize;
use validator::{Validate, ValidationError};

pub use app::{App, Environment};
pub use database::Database;
pub use harness::Harness;
pub use hub::Hub;
pub use observability::{LogFormat, Observability};
pub use runs::Runs;
pub use search::{Brave, Exa, Provider, Rerank, RerankApi, Search, Searxng, SiteApis, Tavily};
pub use sign_in::{SignIn, TokenKey};

fn every_agent_has_scopes(config: &Config) -> Result<(), ValidationError> {
    if config
        .harness
        .agents
        .iter()
        .any(|agent| !config.runs.scopes.contains_key(agent))
    {
        return Err(ValidationError::new("scopes")
            .with_message("runs.scopes must list every agent in harness.agents".into()));
    }
    Ok(())
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
#[validate(schema(function = "every_agent_has_scopes"))]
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
    pub hub: Hub,
    #[validate(nested)]
    pub search: Search,
    #[validate(nested)]
    pub sign_in: SignIn,
    #[validate(nested)]
    pub runs: Runs,
}

impl Config {
    pub fn load() -> anyhow::Result<Self> {
        let config: Self = Figment::new()
            .merge(Toml::file_exact("config.toml"))
            .merge(Env::prefixed("ZUMI_API_").split("__"))
            .extract()
            .context("failed to load the configuration")?;
        config.validate().context("invalid configuration")?;
        Ok(config)
    }
}
