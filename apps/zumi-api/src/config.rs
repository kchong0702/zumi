mod app;
mod connections;
mod database;
mod gitea;
mod harness;
mod hindsight;
mod marketplace;
mod mcp;
mod nats;
mod preferences;
mod rerank;
mod runs;
mod schedules;
mod search;
mod sign_in;
mod sources;
mod uploads;
mod validation;

use anyhow::Context;
use figment::{
    Figment,
    providers::{Env, Format, Toml},
};
use serde::Deserialize;
use validator::Validate;

pub use app::{App, Environment};
pub use connections::{Connections, OAuthClient};
pub use database::Database;
pub use gitea::GiteaServer;
pub use harness::HarnessServer;
pub use hindsight::HindsightServer;
pub use marketplace::Marketplace;
pub use mcp::Mcp;
pub use nats::NatsServer;
pub use preferences::Preferences;
pub use rerank::{Rerank, RerankApi};
pub use runs::Runs;
pub use schedules::Schedules;
pub use search::{Provider, ProviderSettings, Search, Site};
pub use sign_in::{OfflineTokenEncryptionKey, SignIn};
pub use sources::Sources;
pub use uploads::Uploads;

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
    pub nats: NatsServer,
    #[validate(nested)]
    pub mcp: Mcp,
    #[validate(nested)]
    pub search: Search,
    #[validate(nested)]
    pub rerank: Rerank,
    #[validate(nested)]
    pub sign_in: SignIn,
    #[validate(nested)]
    pub runs: Runs,
    #[validate(nested)]
    pub schedules: Schedules,
    #[validate(nested)]
    pub marketplace: Marketplace,
    #[validate(nested)]
    pub connections: Connections,
    #[validate(nested)]
    pub gitea: GiteaServer,
    #[validate(nested)]
    pub sources: Sources,
    #[validate(nested)]
    pub uploads: Uploads,
    #[validate(nested)]
    pub preferences: Preferences,
    #[validate(nested)]
    pub hindsight: HindsightServer,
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

    use super::{Config, Environment, Provider};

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
            "no allowed hosts",
            ("ZUMI_API_MCP__ALLOWED_HOSTS", "[]"),
            "mcp.allowed_hosts",
        ),
        (
            "an encryption key that isn't 32 bytes",
            ("ZUMI_API_SIGN_IN__OFFLINE_TOKEN_ENCRYPTION_KEY", "c2hvcnQ="),
            "must be 32 bytes in standard base64",
        ),
        (
            "a zero session idle time",
            ("ZUMI_API_SIGN_IN__SESSION_IDLE", "0s"),
            "sign_in.session_idle",
        ),
        (
            "a zero wiki token life",
            ("ZUMI_API_GITEA__TOKEN_TTL", "0s"),
            "gitea.token_ttl",
        ),
        (
            "a source storage address that isn't a URL",
            ("ZUMI_API_SOURCES__URL", "r2"),
            "sources.url",
        ),
        (
            "no room for source files",
            ("ZUMI_API_SOURCES__MAX_BYTES", "0"),
            "sources.max_bytes",
        ),
        (
            "a zero run age",
            ("ZUMI_API_RUNS__MAX_AGE", "0s"),
            "runs.max_age",
        ),
        (
            "no room for scheduled jobs",
            ("ZUMI_API_SCHEDULES__MAX_PER_USER", "0"),
            "schedules.max_per_user",
        ),
        (
            "a zero wait between tries to start a job",
            ("ZUMI_API_SCHEDULES__RETRY_EVERY", "0s"),
            "schedules.retry_every",
        ),
        (
            "a NATS url that isn't one",
            ("ZUMI_API_NATS__URL", "http://localhost:4222"),
            "nats.url",
        ),
        (
            "a zero wait for an acknowledgement",
            ("ZUMI_API_NATS__ACK_WAIT", "0s"),
            "nats.ack_wait",
        ),
        (
            "no run scopes",
            ("ZUMI_API_RUNS__SCOPES", "[]"),
            "runs.scopes",
        ),
        (
            "no channel service client",
            ("ZUMI_API_PREFERENCES__CHANNEL_CLIENT_ID", "\"\""),
            "preferences.channel_client_id",
        ),
        (
            "no search providers",
            ("ZUMI_API_SEARCH__PRIORITY", "[]"),
            "search.priority: must list at least one provider",
        ),
        (
            "a search provider's url that isn't one",
            ("ZUMI_API_SEARCH__PROVIDERS__EXA__URL", "exa"),
            "search.providers[0].url",
        ),
        (
            "a public site's url that isn't one",
            ("ZUMI_API_SEARCH__PUBLIC_SITES__ARXIV", "arxiv"),
            "search.public_sites",
        ),
        (
            "an unknown search provider",
            ("ZUMI_API_SEARCH__PRIORITY", "[\"google\"]"),
            "google",
        ),
        (
            "a rerank depth below the most results",
            ("ZUMI_API_SEARCH__RERANK_DEPTH", "9"),
            "rerank_depth must be from max_results to max_provider_results",
        ),
        (
            "a rerank depth above the most a provider returns",
            ("ZUMI_API_SEARCH__RERANK_DEPTH", "21"),
            "rerank_depth must be from max_results to max_provider_results",
        ),
        (
            "a cohere reranker without a model",
            ("ZUMI_API_RERANK__API", "cohere"),
            "model must be set for the cohere api",
        ),
        (
            "a zero rerank timeout",
            ("ZUMI_API_RERANK__TIMEOUT", "0s"),
            "rerank.timeout",
        ),
        (
            "a zero default daily limit",
            ("ZUMI_API_PREFERENCES__DEFAULT_DAILY_LIMIT", "0"),
            "preferences.default_daily_limit",
        ),
        (
            "a blank hindsight api key",
            ("ZUMI_API_HINDSIGHT__API_KEY", "\" \""),
            "must not be empty for key \"hindsight.api_key\"",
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
        jail.set_env("ZUMI_API_HINDSIGHT__API_KEY", "hindsight-key");

        jail.set_env(
            "ZUMI_API_SIGN_IN__OFFLINE_TOKEN_ENCRYPTION_KEY",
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
            assert_eq!(config.mcp.audience, "zumi-mcp");
            assert_eq!(config.sign_in.client_id, "zumi-app");
            assert_eq!(config.sign_in.offline_token_encryption_key.0, [0; 32]);
            assert_eq!(config.runs.client_id, "zumi-harness");
            assert_eq!(
                config.runs.scopes,
                ["search", "browse", "schedule", "connections", "tasks"]
            );
            assert_eq!(config.schedules.max_per_user, 50);
            assert_eq!(config.gitea.token_ttl.as_secs(), 86_400);
            assert_eq!(config.sources.max_bytes, 50_000_000);
            assert!(config.nats.url.is_none());
            assert!(config.nats.credentials.is_none());
            assert!((config.preferences.default_daily_limit - 5.0).abs() < f64::EPSILON);
            assert_eq!(config.hindsight.url.as_str(), "http://localhost:8890/");

            Ok(())
        });
    }

    #[test]
    fn reads_the_example_env_as_the_dev_encryption_key_and_no_search_keys_or_searxng() {
        Jail::expect_with(|jail| {
            jail.clear_env();
            jail.create_file("config.toml", CONFIG)?;

            let example_lines: Vec<&str> = ENV_EXAMPLE
                .lines()
                .filter(|line| {
                    [
                        "ZUMI_API_SEARCH__",
                        "ZUMI_API_SIGN_IN__",
                        "ZUMI_API_CONNECTIONS__",
                        "ZUMI_API_HINDSIGHT__",
                    ]
                    .iter()
                    .any(|section| line.starts_with(section))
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
                &config.sign_in.offline_token_encryption_key.0,
                b"dev-zumi-api-token-key-32-bytes!"
            );
            for provider in [Provider::Exa, Provider::Tavily, Provider::Brave] {
                assert_eq!(
                    config.search.providers[&provider].api_key.expose_secret(),
                    ""
                );
            }

            assert_eq!(config.search.providers[&Provider::Searxng].url, "");
            assert_eq!(config.rerank.url, "");
            assert_eq!(config.connections.google.client_id, "");
            assert_eq!(config.connections.google.client_secret.expose_secret(), "");
            assert_eq!(config.search.default_results, 5);
            assert_eq!(config.mcp.allowed_hosts, ["localhost", "127.0.0.1", "::1"]);
            assert_eq!(
                config.hindsight.api_key.expose_secret(),
                "dev-hindsight-api-key"
            );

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
            jail.set_env("ZUMI_API_NATS__URL", "tls://connect.ngs.global");
            jail.set_env("ZUMI_API_NATS__CREDENTIALS", "/run/secrets/nats.creds");

            let config = load()?;

            assert_eq!(config.app.port.get(), 9000);
            assert_eq!(config.app.request_timeout.as_secs(), 180);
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
    fn refuses_a_priority_provider_that_has_no_settings() {
        Jail::expect_with(|jail| {
            jail.clear_env();
            jail.create_file(
                "config.toml",
                &CONFIG.replace(
                    "[search.providers.tavily]\nurl = \"https://api.tavily.com\"\n",
                    "",
                ),
            )?;
            set_secrets(jail);

            let Err(error) = load() else {
                panic!("a config with no Tavily settings loaded");
            };

            assert!(error.contains("priority lists Tavily"), "{error}");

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
