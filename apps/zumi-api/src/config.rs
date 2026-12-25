mod app;
mod database;
mod harness;
mod hub;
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
pub use runs::Runs;
pub use search::{Brave, Exa, Provider, Rerank, RerankApi, Search, Searxng, SiteApis, Tavily};
pub use sign_in::{SignIn, TokenKey};

fn validate_run_scopes(config: &Config) -> Result<(), ValidationError> {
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
#[validate(schema(function = "validate_run_scopes"))]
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

    type BadConfig = (&'static str, (&'static str, &'static str), &'static str);

    const BAD_CONFIGS: &[BadConfig] = &[
        ("an unknown key", ("ZUMI_API_APP__COLOUR", "blue"), "colour"),
        ("an unknown env", ("ZUMI_API_APP__ENV", "qa"), "qa"),
        (
            "an empty schema",
            ("ZUMI_API_DATABASE__SCHEMA_NAME", "\"\""),
            "database.schema_name",
        ),
        (
            "a blank database url",
            ("ZUMI_API_DATABASE__URL", "\" \""),
            "must not be empty for key \"database.url\"",
        ),
        (
            "a zero timeout",
            ("ZUMI_API_APP__REQUEST_TIMEOUT", "0s"),
            "app.request_timeout",
        ),
        (
            "a zero acquire timeout",
            ("ZUMI_API_DATABASE__ACQUIRE_TIMEOUT", "0s"),
            "database.acquire_timeout",
        ),
        (
            "a zero search timeout",
            ("ZUMI_API_SEARCH__TIMEOUT", "0s"),
            "search.timeout",
        ),
        (
            "no agents",
            ("ZUMI_API_HARNESS__AGENTS", "[]"),
            "harness.agents",
        ),
        (
            "no allowed hosts",
            ("ZUMI_API_HUB__ALLOWED_HOSTS", "[]"),
            "hub.allowed_hosts",
        ),
        (
            "a zero tool call id limit",
            ("ZUMI_API_HUB__MAX_TOOL_CALL_ID_BYTES", "0"),
            "hub.max_tool_call_id_bytes",
        ),
        (
            "a token key that isn't 32 bytes",
            ("ZUMI_API_SIGN_IN__TOKEN_KEY", "c2hvcnQ="),
            "must be 32 bytes in standard base64",
        ),
        (
            "a zero session idle time",
            ("ZUMI_API_SIGN_IN__SESSION_IDLE", "0s"),
            "sign_in.session_idle",
        ),
        (
            "a zero run age",
            ("ZUMI_API_RUNS__MAX_AGE", "0s"),
            "runs.max_age",
        ),
        (
            "an agent with no run scopes",
            ("ZUMI_API_HARNESS__AGENTS", "[\"zumi\", \"writer\"]"),
            "runs.scopes must list every agent in harness.agents",
        ),
        (
            "no search providers",
            ("ZUMI_API_SEARCH__ORDER", "[]"),
            "search.order: must list at least one provider",
        ),
        (
            "an unknown search provider",
            ("ZUMI_API_SEARCH__ORDER", "[\"google\"]"),
            "google",
        ),
        (
            "a rerank depth below the most results",
            ("ZUMI_API_SEARCH__RERANK__DEPTH", "9"),
            "rerank.depth must be at least max_results",
        ),
        (
            "a rerank depth above what Tavily and Brave return",
            ("ZUMI_API_SEARCH__RERANK__DEPTH", "21"),
            "search.rerank.depth: must be at most 20",
        ),
        (
            "a cohere reranker without a model",
            ("ZUMI_API_SEARCH__RERANK__API", "cohere"),
            "model must be set for the cohere api",
        ),
        (
            "a zero rerank timeout",
            ("ZUMI_API_SEARCH__RERANK__TIMEOUT", "0s"),
            "search.rerank.timeout",
        ),
        (
            "a default above the most results",
            ("ZUMI_API_SEARCH__DEFAULT_RESULTS", "11"),
            "default_results must be from 1 to max_results",
        ),
    ];

    fn set_secrets(jail: &mut Jail) {
        jail.set_env("ZUMI_API_AUTH__CLIENT_SECRET", "secret");
        jail.set_env("ZUMI_API_SIGN_IN__CLIENT_SECRET", "app-secret");

        jail.set_env(
            "ZUMI_API_SIGN_IN__TOKEN_KEY",
            "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
        );
    }

    fn load() -> Result<Config, String> {
        Config::load().map_err(|error| format!("{error:#}"))
    }

    #[test]
    fn loads_the_checked_in_config_with_the_secret_from_the_environment() {
        Jail::expect_with(|jail| {
            jail.clear_env();
            jail.create_file("config.toml", CONFIG)?;
            set_secrets(jail);
            jail.set_env("ZUMI_API_AUTH__CLIENT_SECRET", "from-env");

            let config = load()?;

            assert!(matches!(config.app.env, Environment::Dev));
            assert!(matches!(
                config.observability.log_format,
                telemetry::LogFormat::Json
            ));
            assert_eq!(config.auth.client_id, "zumi-api");
            assert_eq!(config.auth.client_secret.expose_secret(), "from-env");
            assert_eq!(config.database.schema_name, "zumi_api");
            assert_eq!(config.harness.agents, ["zumi", "sothoth"]);
            assert_eq!(config.hub.audience, "zumi-hub");
            assert_eq!(config.sign_in.client_id, "zumi-app");
            assert_eq!(config.sign_in.token_key.0, [0; 32]);
            assert_eq!(config.runs.harness_client_id, "zumi-harness");
            assert_eq!(config.runs.scopes["zumi"], ["search", "browse"]);
            assert_eq!(config.runs.scopes["sothoth"], ["search", "browse"]);

            Ok(())
        });
    }

    #[test]
    fn reads_the_example_env_as_the_dev_token_key_and_no_search_keys_or_searxng() {
        Jail::expect_with(|jail| {
            jail.clear_env();
            jail.create_file("config.toml", CONFIG)?;

            let example_lines: Vec<&str> = ENV_EXAMPLE
                .lines()
                .filter(|line| {
                    line.starts_with("ZUMI_API_SEARCH__") || line.starts_with("ZUMI_API_SIGN_IN__")
                })
                .collect();

            for (key, value) in
                dotenvy::from_read_iter(example_lines.join("\n").as_bytes()).map(Result::unwrap)
            {
                jail.set_env(key, value);
            }

            jail.set_env("ZUMI_API_AUTH__CLIENT_SECRET", "secret");

            let config = load()?;

            assert_eq!(
                &config.sign_in.token_key.0,
                b"dev-zumi-api-token-key-32-bytes!"
            );
            assert_eq!(config.search.exa.api_key.expose_secret(), "");
            assert_eq!(config.search.tavily.api_key.expose_secret(), "");
            assert_eq!(config.search.brave.api_key.expose_secret(), "");
            assert_eq!(config.search.searxng.url, "");
            assert_eq!(config.search.rerank.url, "");
            assert_eq!(config.search.default_results, 5);
            assert_eq!(config.hub.allowed_hosts, ["localhost", "127.0.0.1", "::1"]);
            assert_eq!(config.hub.max_tool_call_id_bytes, 255);

            Ok(())
        });
    }

    #[test]
    fn environment_variables_override_the_file() {
        Jail::expect_with(|jail| {
            jail.clear_env();
            jail.create_file("config.toml", CONFIG)?;
            set_secrets(jail);
            jail.set_env("ZUMI_API_APP__PORT", "9000");
            jail.set_env("ZUMI_API_APP__REQUEST_TIMEOUT", "3m");
            jail.set_env("ZUMI_API_HARNESS__AGENTS", "[zumi]");

            let config = load()?;

            assert_eq!(config.app.port.get(), 9000);
            assert_eq!(config.app.request_timeout.as_secs(), 180);
            assert_eq!(config.harness.agents, ["zumi"]);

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
        for &(name, (key, value), want) in BAD_CONFIGS {
            Jail::expect_with(|jail| {
                jail.clear_env();
                jail.create_file("config.toml", CONFIG)?;
                set_secrets(jail);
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
