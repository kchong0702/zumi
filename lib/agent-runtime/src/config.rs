mod database;
mod ended_runs;
mod leases;
mod server;
mod streams;
mod validation;

use anyhow::Context;
use figment::{
    Figment,
    providers::{Env, Format, Toml},
};
use serde::Deserialize;
use validator::{Validate, ValidationError};

pub use database::Database;
pub use ended_runs::EndedRuns;
pub use leases::Leases;
pub use server::{Environment, Server};
pub use streams::Streams;

const DEFAULTS: &str = include_str!("../config.toml");

fn validate_sections(config: &Config) -> Result<(), ValidationError> {
    let rule = if config.streams.poll_interval >= config.leases.dead_after {
        "streams.poll_interval must be less than leases.dead_after"
    } else if config.streams.batch_bytes >= config.server.max_message_size {
        "streams.batch_bytes must be less than server.max_message_size"
    } else if config.ended_runs.retry_after < config.leases.heartbeat {
        "ended_runs.retry_after must be at least leases.heartbeat"
    } else {
        return Ok(());
    };

    Err(ValidationError::new("sections").with_message(rule.into()))
}

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
#[validate(schema(function = "validate_sections"))]
pub struct Config {
    #[validate(nested)]
    pub server: Server,
    #[validate(nested)]
    pub observability: telemetry::Config,
    #[validate(nested)]
    pub database: Database,
    #[validate(nested)]
    pub leases: Leases,
    #[validate(nested)]
    pub streams: Streams,
    #[validate(nested)]
    pub ended_runs: EndedRuns,
}

impl Config {
    pub fn load() -> anyhow::Result<Self> {
        let config: Self = Figment::new()
            .merge(Toml::string(DEFAULTS))
            .merge(Env::prefixed("AGENT_RUNTIME_").split("__"))
            .extract()
            .context("failed to load the configuration")?;

        config.validate().context("invalid configuration")?;

        Ok(config)
    }
}

#[cfg(test)]
#[expect(
    clippy::result_large_err,
    reason = "figment::Jail closures must return figment::Error"
)]
mod tests {
    use std::time::Duration;

    use figment::Jail;
    use secrecy::ExposeSecret;

    use super::{Config, Environment};

    const URL: &str = "postgresql://zumi:zumi@localhost:5433/zumi";

    const BAD_CONFIGS: &[(&str, (&str, &str), &str)] = &[
        (
            "an unknown key",
            ("AGENT_RUNTIME_SERVER__COLOUR", "blue"),
            "colour",
        ),
        (
            "a blank database url",
            ("AGENT_RUNTIME_DATABASE__URL", "\" \""),
            "must not be empty",
        ),
        (
            "a schema that isn't a plain name",
            ("AGENT_RUNTIME_DATABASE__SCHEMA_NAME", "Agent-Runtime"),
            "database.schema_name",
        ),
        (
            "a relative socket",
            ("AGENT_RUNTIME_SERVER__SOCKET", "agent-runtime.sock"),
            "server.socket",
        ),
        (
            "a single database connection",
            ("AGENT_RUNTIME_DATABASE__MAX_CONNECTIONS", "1"),
            "database.max_connections",
        ),
        (
            "a zero statement timeout",
            ("AGENT_RUNTIME_DATABASE__STATEMENT_TIMEOUT", "0s"),
            "database.statement_timeout",
        ),
        (
            "a lease that dies before two heartbeats",
            ("AGENT_RUNTIME_LEASES__DEAD_AFTER", "15s"),
            "dead_after must be at least twice heartbeat",
        ),
        (
            "a poll slower than a lease dies",
            ("AGENT_RUNTIME_STREAMS__POLL_INTERVAL", "30s"),
            "streams.poll_interval must be less than leases.dead_after",
        ),
        (
            "an event batch as big as a message",
            ("AGENT_RUNTIME_STREAMS__BATCH_BYTES", "67108864"),
            "streams.batch_bytes must be less than server.max_message_size",
        ),
        (
            "an end retried faster than a heartbeat",
            ("AGENT_RUNTIME_ENDED_RUNS__RETRY_AFTER", "5s"),
            "ended_runs.retry_after must be at least leases.heartbeat",
        ),
    ];

    fn load() -> Result<Config, String> {
        Config::load().map_err(|error| format!("{error:#}"))
    }

    #[test]
    fn loads_the_defaults_with_the_database_url_from_the_environment() {
        Jail::expect_with(|jail| {
            jail.clear_env();
            jail.set_env("AGENT_RUNTIME_DATABASE__URL", URL);

            let config = load()?;

            assert!(matches!(config.server.env, Environment::Dev));
            assert!(config.server.exit_with_parent);
            assert_eq!(config.database.url.expose_secret(), URL);
            assert_eq!(config.database.schema_name, "agent_runtime");
            assert_eq!(config.leases.dead_after, Duration::from_secs(30));
            assert_eq!(config.streams.events_retention.as_secs(), 7 * 86_400);
            assert_eq!(config.ended_runs.retry_after, Duration::from_mins(1));

            Ok(())
        });
    }

    #[test]
    fn refuses_to_start_without_a_database_url() {
        Jail::expect_with(|jail| {
            jail.clear_env();

            let Err(error) = load() else {
                panic!("loaded without a database url");
            };

            assert!(error.contains("missing field `url`"), "{error}");

            Ok(())
        });
    }

    #[test]
    fn refuses_bad_settings() {
        for (name, (key, value), expected) in BAD_CONFIGS {
            Jail::expect_with(|jail| {
                jail.clear_env();
                jail.set_env("AGENT_RUNTIME_DATABASE__URL", URL);
                jail.set_env(key, value);

                let Err(error) = load() else {
                    panic!("{name}: loaded");
                };

                assert!(error.contains(expected), "{name}: {error}");

                Ok(())
            });
        }
    }
}
