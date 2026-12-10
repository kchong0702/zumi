#![expect(
    clippy::result_large_err,
    reason = "figment::Jail closures must return figment::Error"
)]

use figment::Jail;
use zumi_api::config::{Config, Environment, LogFormat};

const CONFIG: &str = include_str!("../config.toml");
const ENV_EXAMPLE: &str = include_str!("../.env.example");

fn load(jail: &Jail) -> Result<Config, String> {
    Config::load(&jail.directory().join("config.toml")).map_err(|error| error.to_string())
}

#[test]
fn loads_the_checked_in_config_with_the_secret_from_the_environment() {
    Jail::expect_with(|jail| {
        jail.create_file("config.toml", CONFIG)?;
        jail.set_env("ZUMI_API_AUTH__CLIENT_SECRET", "from-env");

        let config = load(jail)?;

        assert!(matches!(config.app.env, Environment::Dev));
        assert!(matches!(config.observability.log_format, LogFormat::Json));
        assert_eq!(config.auth.client_id, "zumi-api");
        assert_eq!(config.auth.client_secret, "from-env");
        assert_eq!(config.database.schema_name, "zumi_api");
        assert_eq!(config.harness.agents, ["zumi", "sothoth"]);
        Ok(())
    });
}

#[test]
fn reads_a_dotenv_file_next_to_the_config() {
    Jail::expect_with(|jail| {
        jail.create_file("config.toml", CONFIG)?;
        jail.create_file(".env", "ZUMI_API_OBSERVABILITY__SERVICE_NAME=from-dotenv\n")?;
        jail.set_env("ZUMI_API_AUTH__CLIENT_SECRET", "secret");

        let loaded = load(jail);

        unsafe { std::env::remove_var("ZUMI_API_OBSERVABILITY__SERVICE_NAME") };
        assert_eq!(loaded?.observability.service_name, "from-dotenv");
        Ok(())
    });
}

#[test]
fn reads_the_example_env_as_no_search_keys_and_no_searxng() {
    Jail::expect_with(|jail| {
        jail.create_file("config.toml", CONFIG)?;
        let search_lines: Vec<&str> = ENV_EXAMPLE
            .lines()
            .filter(|line| line.starts_with("ZUMI_API_SEARCH__"))
            .collect();
        jail.create_file(".env", &search_lines.join("\n"))?;
        jail.set_env("ZUMI_API_AUTH__CLIENT_SECRET", "secret");

        let config = load(jail)?;

        assert_eq!(config.search.exa_api_key, "");
        assert_eq!(config.search.brave_api_key, "");
        assert_eq!(config.search.searxng_url, "");
        assert_eq!(config.search.default_results, 5);
        assert_eq!(config.hub.allowed_hosts, ["localhost", "127.0.0.1", "::1"]);
        assert_eq!(config.hub.max_tool_call_id_bytes, 255);
        Ok(())
    });
}

#[test]
fn environment_variables_override_the_file() {
    Jail::expect_with(|jail| {
        jail.create_file("config.toml", CONFIG)?;
        jail.set_env("ZUMI_API_AUTH__CLIENT_SECRET", "secret");
        jail.set_env("ZUMI_API_APP__PORT", "9000");
        jail.set_env("ZUMI_API_APP__REQUEST_TIMEOUT", "2m");
        jail.set_env("ZUMI_API_HARNESS__AGENTS", "[zumi]");

        let config = load(jail)?;

        assert_eq!(config.app.port, 9000);
        assert_eq!(config.app.request_timeout.as_secs(), 120);
        assert_eq!(config.harness.agents, ["zumi"]);
        Ok(())
    });
}

#[test]
fn refuses_a_bad_config() {
    let cases = [
        ("no client secret", None, "client_secret"),
        (
            "an unknown key",
            Some(("ZUMI_API_APP__COLOUR", "blue")),
            "colour",
        ),
        ("an unknown env", Some(("ZUMI_API_APP__ENV", "qa")), "qa"),
        (
            "an empty schema",
            Some(("ZUMI_API_DATABASE__SCHEMA_NAME", "\"\"")),
            "database.schema_name is required",
        ),
        (
            "a zero timeout",
            Some(("ZUMI_API_APP__REQUEST_TIMEOUT", "0s")),
            "app.request_timeout must be positive",
        ),
        (
            "a zero acquire timeout",
            Some(("ZUMI_API_DATABASE__ACQUIRE_TIMEOUT", "0s")),
            "database.acquire_timeout must be positive",
        ),
        (
            "a zero search timeout",
            Some(("ZUMI_API_SEARCH__TIMEOUT", "0s")),
            "search.timeout must be positive",
        ),
        (
            "port 0",
            Some(("ZUMI_API_APP__PORT", "0")),
            "app.port must be positive",
        ),
        (
            "no agents",
            Some(("ZUMI_API_HARNESS__AGENTS", "[]")),
            "harness.agents",
        ),
        (
            "no allowed hosts",
            Some(("ZUMI_API_HUB__ALLOWED_HOSTS", "[]")),
            "hub.allowed_hosts",
        ),
        (
            "a zero tool call id limit",
            Some(("ZUMI_API_HUB__MAX_TOOL_CALL_ID_BYTES", "0")),
            "hub.max_tool_call_id_bytes must be positive",
        ),
        (
            "a default above the most results",
            Some(("ZUMI_API_SEARCH__DEFAULT_RESULTS", "11")),
            "search.default_results must be from 1 to search.max_results",
        ),
    ];
    for (name, env, want) in cases {
        Jail::expect_with(|jail| {
            jail.clear_env();
            jail.create_file("config.toml", CONFIG)?;
            if name != "no client secret" {
                jail.set_env("ZUMI_API_AUTH__CLIENT_SECRET", "secret");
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
