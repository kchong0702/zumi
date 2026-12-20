#![expect(
    clippy::result_large_err,
    reason = "figment::Jail closures must return figment::Error"
)]

use channel_service::config::{Config, Environment, LogFormat};
use figment::Jail;

const CONFIG: &str = include_str!("../config.toml");

fn load(jail: &Jail) -> Result<Config, String> {
    Config::load(&jail.directory().join("config.toml")).map_err(|error| error.to_string())
}

#[test]
fn loads_the_checked_in_config_with_the_secret_from_the_environment() {
    Jail::expect_with(|jail| {
        jail.create_file("config.toml", CONFIG)?;
        jail.set_env("ZUMI_CHANNEL_AUTH__CLIENT_SECRET", "from-env");

        let config = load(jail)?;

        assert!(matches!(config.app.env, Environment::Dev));
        assert!(matches!(config.observability.log_format, LogFormat::Json));
        assert_eq!(config.auth.client_secret, "from-env");
        assert_eq!(config.harness.agent, "sothoth");
        assert_eq!(config.websocket.send_buffer.get(), 256);
        Ok(())
    });
}

#[test]
fn reads_a_dotenv_file_next_to_the_config() {
    Jail::expect_with(|jail| {
        jail.create_file("config.toml", CONFIG)?;
        jail.create_file(
            ".env",
            "ZUMI_CHANNEL_OBSERVABILITY__SERVICE_NAME=from-dotenv\n",
        )?;
        jail.set_env("ZUMI_CHANNEL_AUTH__CLIENT_SECRET", "secret");

        assert_eq!(load(jail)?.observability.service_name, "from-dotenv");
        Ok(())
    });
}

#[test]
fn environment_variables_override_the_file() {
    Jail::expect_with(|jail| {
        jail.create_file("config.toml", CONFIG)?;
        jail.set_env("ZUMI_CHANNEL_AUTH__CLIENT_SECRET", "secret");
        jail.set_env("ZUMI_CHANNEL_APP__PORT", "9000");
        jail.set_env("ZUMI_CHANNEL_RELAY__GIVE_UP_AFTER", "2m");
        jail.set_env("ZUMI_CHANNEL_DATABASE__SCHEMA_NAME", "scratch");

        let config = load(jail)?;

        assert_eq!(config.app.port, 9000);
        assert_eq!(config.relay.give_up_after.as_secs(), 120);
        assert_eq!(config.database.schema_name, "scratch");
        Ok(())
    });
}

#[test]
fn refuses_a_bad_config() {
    let cases = [
        ("no client secret", None, "client_secret"),
        (
            "an unknown key",
            Some(("ZUMI_CHANNEL_APP__COLOUR", "blue")),
            "colour",
        ),
        (
            "an unknown env",
            Some(("ZUMI_CHANNEL_APP__ENV", "qa")),
            "qa",
        ),
        (
            "a zero send buffer",
            Some(("ZUMI_CHANNEL_WEBSOCKET__SEND_BUFFER", "0")),
            "send_buffer",
        ),
        (
            "a reconnect_max below reconnect_initial",
            Some(("ZUMI_CHANNEL_RELAY__RECONNECT_MAX", "500ms")),
            "relay.reconnect_max",
        ),
        (
            "a give_up_after below reconnect_max",
            Some(("ZUMI_CHANNEL_RELAY__GIVE_UP_AFTER", "500ms")),
            "relay.give_up_after",
        ),
        (
            "a ping_interval no longer than write_timeout",
            Some(("ZUMI_CHANNEL_WEBSOCKET__PING_INTERVAL", "10s")),
            "websocket.ping_interval",
        ),
        (
            "an empty schema",
            Some(("ZUMI_CHANNEL_DATABASE__SCHEMA_NAME", "\"\"")),
            "database.schema_name is required",
        ),
        (
            "a zero timeout",
            Some(("ZUMI_CHANNEL_HARNESS__IDLE_TIMEOUT", "0s")),
            "harness.idle_timeout must be positive",
        ),
        (
            "port 0",
            Some(("ZUMI_CHANNEL_APP__PORT", "0")),
            "app.port must be positive",
        ),
        (
            "no allowed origins",
            Some(("ZUMI_CHANNEL_WEBSOCKET__ALLOWED_ORIGINS", "[]")),
            "websocket.allowed_origins",
        ),
    ];
    for (name, env, want) in cases {
        Jail::expect_with(|jail| {
            jail.clear_env();
            jail.create_file("config.toml", CONFIG)?;
            if name != "no client secret" {
                jail.set_env("ZUMI_CHANNEL_AUTH__CLIENT_SECRET", "secret");
            }
            if let Some((key, value)) = env {
                jail.set_env(key, value);
            }

            let Err(error) = load(jail) else {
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
    Jail::expect_with(|jail| {
        let Err(error) = Config::load(&jail.directory().join("absent.toml")) else {
            panic!("a missing config loaded");
        };
        assert!(error.to_string().contains("absent.toml"), "{error}");
        Ok(())
    });
}
