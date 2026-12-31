mod app;
mod database;
mod harness;
mod nats;
mod relay;
mod validation;
mod websocket;
mod zumi_api;

use anyhow::Context;
use figment::{
    Figment,
    providers::{Env, Format, Toml},
};
use serde::Deserialize;
use validator::Validate;

pub use app::{App, Environment};
pub use database::Database;
pub use harness::HarnessServer;
pub use nats::NatsServer;
pub use relay::Relay;
pub use websocket::WebSocket;
pub use zumi_api::ZumiApiServer;

#[derive(Deserialize, Validate)]
#[serde(deny_unknown_fields)]
pub struct Config {
    #[validate(nested)]
    pub app: App,
    #[validate(nested)]
    pub observability: telemetry::Config,
    #[validate(nested)]
    pub database: Database,
    #[validate(nested)]
    pub auth: keycloak_auth::Config,
    #[validate(nested)]
    pub harness: HarnessServer,
    #[validate(nested)]
    pub zumi_api: ZumiApiServer,
    #[validate(nested)]
    pub nats: NatsServer,
    #[validate(nested)]
    pub relay: Relay,
    #[validate(nested)]
    pub websocket: WebSocket,
}

impl Config {
    pub fn load() -> anyhow::Result<Self> {
        let config: Self = Figment::new()
            .merge(Toml::file_exact("config.toml"))
            .merge(Env::prefixed("CHANNEL_SERVICE_").split("__"))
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
    use figment::Jail;
    use secrecy::ExposeSecret;

    use super::{Config, Environment};

    const CONFIG: &str = include_str!("../config.toml");
    const ENV_EXAMPLE: &str = include_str!("../.env.example");

    fn load() -> Result<Config, String> {
        Config::load().map_err(|error| format!("{error:#}"))
    }

    #[test]
    fn loads_the_checked_in_config_with_the_secret_from_the_environment() {
        Jail::expect_with(|jail| {
            jail.clear_env();
            jail.create_file("config.toml", CONFIG)?;
            jail.set_env("CHANNEL_SERVICE_AUTH__CLIENT_SECRET", "from-env");

            let config = load()?;

            assert!(matches!(config.app.env, Environment::Dev));
            assert!(matches!(
                config.observability.log_format,
                telemetry::LogFormat::Json
            ));
            assert_eq!(config.auth.client_secret.expose_secret(), "from-env");
            assert_eq!(config.websocket.send_buffer.get(), 256);
            assert!(config.nats.url.is_none());
            assert!(config.nats.credentials.is_none());

            Ok(())
        });
    }

    #[test]
    fn the_example_dotenv_also_allows_the_tauri_dev_server() {
        Jail::expect_with(|jail| {
            jail.clear_env();
            jail.create_file("config.toml", CONFIG)?;
            jail.set_env("CHANNEL_SERVICE_AUTH__CLIENT_SECRET", "secret");
            let mut origins = load()?.websocket.allowed_origins;

            for (key, value) in dotenvy::from_read_iter(ENV_EXAMPLE.as_bytes()).map(Result::unwrap)
            {
                jail.set_env(key, value);
            }

            origins.push("http://localhost:1420".into());

            assert_eq!(load()?.websocket.allowed_origins, origins);

            Ok(())
        });
    }

    #[test]
    fn environment_variables_override_the_file() {
        Jail::expect_with(|jail| {
            jail.clear_env();
            jail.create_file("config.toml", CONFIG)?;
            jail.set_env("CHANNEL_SERVICE_AUTH__CLIENT_SECRET", "secret");
            jail.set_env("CHANNEL_SERVICE_APP__PORT", "9000");
            jail.set_env("CHANNEL_SERVICE_RELAY__GIVE_UP_AFTER", "2m");
            jail.set_env("CHANNEL_SERVICE_DATABASE__SCHEMA_NAME", "scratch");
            jail.set_env("CHANNEL_SERVICE_NATS__URL", "tls://connect.ngs.global");
            jail.set_env(
                "CHANNEL_SERVICE_NATS__CREDENTIALS",
                "/run/secrets/nats.creds",
            );

            let config = load()?;

            assert_eq!(config.app.port.get(), 9000);
            assert_eq!(config.relay.give_up_after.as_secs(), 120);
            assert_eq!(config.database.schema_name, "scratch");
            assert_eq!(config.nats.url.unwrap().host(), "connect.ngs.global");
            assert_eq!(
                config.nats.credentials.unwrap().to_str(),
                Some("/run/secrets/nats.creds")
            );

            Ok(())
        });
    }

    #[test]
    fn refuses_a_missing_secret() {
        Jail::expect_with(|jail| {
            jail.clear_env();
            jail.create_file("config.toml", CONFIG)?;

            let Err(error) = load() else {
                panic!("a config with no client secret loaded");
            };

            assert!(error.contains("client_secret"), "{error}");

            Ok(())
        });
    }

    #[test]
    fn refuses_a_bad_config() {
        let cases = [
            (
                "an unknown key",
                ("CHANNEL_SERVICE_APP__COLOUR", "blue"),
                "colour",
            ),
            ("an unknown env", ("CHANNEL_SERVICE_APP__ENV", "qa"), "qa"),
            (
                "a zero send buffer",
                ("CHANNEL_SERVICE_WEBSOCKET__SEND_BUFFER", "0"),
                "send_buffer",
            ),
            (
                "a reconnect_max below reconnect_initial",
                ("CHANNEL_SERVICE_RELAY__RECONNECT_MAX", "500ms"),
                "reconnect_max must not be shorter",
            ),
            (
                "a give_up_after below reconnect_initial",
                ("CHANNEL_SERVICE_RELAY__GIVE_UP_AFTER", "500ms"),
                "give_up_after must be longer",
            ),
            (
                "a ping_interval no longer than write_timeout",
                ("CHANNEL_SERVICE_WEBSOCKET__PING_INTERVAL", "10s"),
                "ping_interval must be longer",
            ),
            (
                "an empty schema",
                ("CHANNEL_SERVICE_DATABASE__SCHEMA_NAME", "\"\""),
                "database.schema_name",
            ),
            (
                "a zero timeout",
                ("CHANNEL_SERVICE_HARNESS__IDLE_TIMEOUT", "0s"),
                "harness.idle_timeout: must be longer than zero",
            ),
            (
                "a harness url without a scheme",
                ("CHANNEL_SERVICE_HARNESS__URL", "harness"),
                "harness.url",
            ),
            (
                "a Zumi API url without a scheme",
                ("CHANNEL_SERVICE_ZUMI_API__URL", "zumi-api"),
                "zumi_api.url",
            ),
            (
                "a zero Zumi API timeout",
                ("CHANNEL_SERVICE_ZUMI_API__TIMEOUT", "0s"),
                "zumi_api.timeout",
            ),
            (
                "a NATS url that isn't one",
                ("CHANNEL_SERVICE_NATS__URL", "http://localhost:4222"),
                "nats.url",
            ),
            (
                "no name for the stream of started runs",
                ("CHANNEL_SERVICE_NATS__RUNS_STARTED_STREAM", "\"\""),
                "nats.runs_started_stream",
            ),
            ("port 0", ("CHANNEL_SERVICE_APP__PORT", "0"), "app.port"),
            (
                "an empty database url",
                ("CHANNEL_SERVICE_DATABASE__URL", ""),
                "must not be empty for key \"database.url\"",
            ),
            (
                "a blank database url",
                ("CHANNEL_SERVICE_DATABASE__URL", "\" \""),
                "must not be empty for key \"database.url\"",
            ),
            (
                "a blank client secret",
                ("CHANNEL_SERVICE_AUTH__CLIENT_SECRET", "\" \""),
                "must not be empty for key \"auth.client_secret\"",
            ),
            (
                "no allowed origins",
                ("CHANNEL_SERVICE_WEBSOCKET__ALLOWED_ORIGINS", "[]"),
                "websocket.allowed_origins",
            ),
        ];

        for (name, (key, value), want) in cases {
            Jail::expect_with(|jail| {
                jail.clear_env();
                jail.create_file("config.toml", CONFIG)?;
                jail.set_env("CHANNEL_SERVICE_AUTH__CLIENT_SECRET", "secret");
                jail.set_env(key, value);

                let Err(error) = load() else {
                    panic!("{name}: the config loaded");
                };

                assert!(
                    error.to_lowercase().contains(want),
                    "{name}: {error:?} does not name {want}"
                );

                Ok(())
            });
        }
    }

    #[test]
    fn refuses_a_missing_file() {
        Jail::expect_with(|_| {
            let Err(error) = load() else {
                panic!("a missing config loaded");
            };

            assert!(error.contains("config.toml"), "{error}");

            Ok(())
        });
    }
}
