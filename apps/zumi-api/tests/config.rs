#![expect(
    clippy::result_large_err,
    reason = "figment::Jail closures must return figment::Error"
)]

use figment::Jail;
use zumi_api::config::{Config, Environment, LogFormat};

const CONFIG: &str = include_str!("../config.toml");
const ENV_EXAMPLE: &str = include_str!("../.env.example");

fn set_secrets(jail: &mut Jail) {
    jail.set_env("ZUMI_API_AUTH__CLIENT_SECRET", "secret");
    jail.set_env("ZUMI_API_SIGN_IN__CLIENT_SECRET", "app-secret");
    jail.set_env(
        "ZUMI_API_SIGN_IN__TOKEN_KEY",
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
    );
}

fn load(jail: &Jail) -> Result<Config, String> {
    Config::load(&jail.directory().join("config.toml")).map_err(|error| error.to_string())
}

#[test]
fn loads_the_checked_in_config_with_the_secret_from_the_environment() {
    Jail::expect_with(|jail| {
        jail.create_file("config.toml", CONFIG)?;
        set_secrets(jail);
        jail.set_env("ZUMI_API_AUTH__CLIENT_SECRET", "from-env");

        let config = load(jail)?;

        assert!(matches!(config.app.env, Environment::Dev));
        assert!(matches!(config.observability.log_format, LogFormat::Json));
        assert_eq!(config.auth.client_id, "zumi-api");
        assert_eq!(config.auth.client_secret, "from-env");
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
fn reads_a_dotenv_file_next_to_the_config() {
    Jail::expect_with(|jail| {
        jail.create_file("config.toml", CONFIG)?;
        jail.create_file(".env", "ZUMI_API_OBSERVABILITY__SERVICE_NAME=from-dotenv\n")?;
        set_secrets(jail);

        let loaded = load(jail);

        unsafe { std::env::remove_var("ZUMI_API_OBSERVABILITY__SERVICE_NAME") };
        assert_eq!(loaded?.observability.service_name, "from-dotenv");
        Ok(())
    });
}

#[test]
fn reads_the_example_env_as_the_dev_token_key_and_no_search_keys_or_searxng() {
    Jail::expect_with(|jail| {
        jail.create_file("config.toml", CONFIG)?;
        let example_lines: Vec<&str> = ENV_EXAMPLE
            .lines()
            .filter(|line| {
                line.starts_with("ZUMI_API_SEARCH__") || line.starts_with("ZUMI_API_SIGN_IN__")
            })
            .collect();
        jail.create_file(".env", &example_lines.join("\n"))?;
        jail.set_env("ZUMI_API_AUTH__CLIENT_SECRET", "secret");

        let config = load(jail)?;

        assert_eq!(
            &config.sign_in.token_key.0,
            b"dev-zumi-api-token-key-32-bytes!"
        );
        assert_eq!(config.search.exa.api_key, "");
        assert_eq!(config.search.tavily.api_key, "");
        assert_eq!(config.search.brave.api_key, "");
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
        jail.create_file("config.toml", CONFIG)?;
        set_secrets(jail);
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

type BadConfig = (
    &'static str,
    Option<(&'static str, &'static str)>,
    &'static str,
);

const BAD_CONFIGS: &[BadConfig] = &[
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
        "a token key that isn't 32 bytes",
        Some(("ZUMI_API_SIGN_IN__TOKEN_KEY", "c2hvcnQ=")),
        "must be 32 bytes in standard base64",
    ),
    (
        "a zero session idle time",
        Some(("ZUMI_API_SIGN_IN__SESSION_IDLE", "0s")),
        "sign_in.session_idle must be positive",
    ),
    (
        "a zero run age",
        Some(("ZUMI_API_RUNS__MAX_AGE", "0s")),
        "runs.max_age must be positive",
    ),
    (
        "an agent with no run scopes",
        Some(("ZUMI_API_HARNESS__AGENTS", "[\"zumi\", \"writer\"]")),
        "runs.scopes must list every agent in harness.agents",
    ),
    (
        "no search providers",
        Some(("ZUMI_API_SEARCH__ORDER", "[]")),
        "search.order must list at least one provider",
    ),
    (
        "an unknown search provider",
        Some(("ZUMI_API_SEARCH__ORDER", "[\"google\"]")),
        "google",
    ),
    (
        "a rerank depth below the most results",
        Some(("ZUMI_API_SEARCH__RERANK__DEPTH", "9")),
        "search.rerank.depth must be at least search.max_results",
    ),
    (
        "a rerank depth above what Tavily and Brave return",
        Some(("ZUMI_API_SEARCH__RERANK__DEPTH", "21")),
        "search.rerank.depth must be at most 20",
    ),
    (
        "a cohere reranker without a model",
        Some(("ZUMI_API_SEARCH__RERANK__API", "cohere")),
        "search.rerank.model must be set for the cohere api",
    ),
    (
        "a zero rerank timeout",
        Some(("ZUMI_API_SEARCH__RERANK__TIMEOUT", "0s")),
        "search.rerank.timeout must be positive",
    ),
    (
        "a default above the most results",
        Some(("ZUMI_API_SEARCH__DEFAULT_RESULTS", "11")),
        "search.default_results must be from 1 to search.max_results",
    ),
];

#[test]
fn refuses_a_bad_config() {
    for &(name, env, want) in BAD_CONFIGS {
        Jail::expect_with(|jail| {
            jail.clear_env();
            jail.create_file("config.toml", CONFIG)?;
            if name != "no client secret" {
                set_secrets(jail);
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
