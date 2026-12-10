mod error;

use std::{collections::BTreeMap, path::Path, time::Duration};

use base64::{Engine, prelude::BASE64_STANDARD};
use figment::{
    Figment,
    providers::{Env, Format, Toml},
};
use serde::{Deserialize, Deserializer, de};

pub use error::Error;

/// Where the service runs.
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

/// Which environment and version this is, where it listens, and how long outgoing calls may take.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct App {
    pub env: Environment,
    /// The service's release version.
    pub version: String,
    pub host: String,
    pub port: u16,
    /// Bounds each call to Keycloak or the harness, from connecting to the last byte.
    #[serde(with = "humantime_serde")]
    pub request_timeout: Duration,
}

/// How logs are written.
#[derive(Debug, Clone, Copy, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum LogFormat {
    Json,
    Text,
}

/// Logging and tracing.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Observability {
    pub service_name: String,
    /// A `tracing` filter, such as `info`.
    pub log_level: String,
    pub log_format: LogFormat,
    /// Whether to send traces over OTLP HTTP to `otlp_endpoint`.
    pub tracing_enabled: bool,
    pub otlp_endpoint: String,
}

/// The Postgres connection.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Database {
    pub url: String,
    /// The schema that holds the service's tables.
    pub schema_name: String,
    /// Longest wait for a connection, after which the query fails.
    #[serde(with = "humantime_serde")]
    pub acquire_timeout: Duration,
}

/// Where the harness is and whose threads the app may read.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Harness {
    pub url: String,
    /// The audience of the token exchanged for each harness call.
    pub audience: String,
    /// The agents whose threads the app may read, such as `zumi`.
    pub agents: Vec<String>,
}

/// Where each web search provider is, the keys of those that need one, and the limits on results.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Search {
    pub exa_url: String,
    /// Exa is skipped while this is empty.
    #[serde(default)]
    pub exa_api_key: String,
    pub brave_url: String,
    /// Brave is skipped while this is empty.
    #[serde(default)]
    pub brave_api_key: String,
    /// The self-hosted `SearXNG`, skipped while this is empty.
    #[serde(default)]
    pub searxng_url: String,
    pub openalex_url: String,
    pub arxiv_url: String,
    pub github_url: String,
    pub wikipedia_url: String,
    pub stack_exchange_url: String,
    /// Results a search returns when the caller asks for no number.
    pub default_results: u8,
    /// Most results a caller may ask for.
    pub max_results: u8,
    /// Most characters of each result's text, the rest cut.
    pub max_text_chars: usize,
    /// Bounds each request to a search provider, from connecting to the last byte.
    #[serde(with = "humantime_serde")]
    pub timeout: Duration,
}

/// The MCP hub at `/api/mcp`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Hub {
    /// The audience a run token needs, such as `zumi-hub`.
    pub audience: String,
    /// The `Host` values the hub answers, such as `localhost`; any other gets 403.
    pub allowed_hosts: Vec<String>,
    /// The longest `Idempotency-Key`, in bytes, the hub stores a result under; a longer one is
    /// ignored.
    pub max_tool_call_id_bytes: usize,
}

/// The AES-256-GCM key that encrypts offline tokens, read from 32 bytes in standard base64.
pub struct TokenKey(pub [u8; 32]);

impl<'de> Deserialize<'de> for TokenKey {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let encoded = String::deserialize(deserializer)?;
        BASE64_STANDARD
            .decode(encoded)
            .ok()
            .and_then(|key| key.try_into().ok())
            .map(Self)
            .ok_or_else(|| de::Error::custom("must be 32 bytes in standard base64"))
    }
}

/// The app's sign-in, which the service completes as the app's Keycloak client.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SignIn {
    /// The app's Keycloak client, such as `zumi-app`.
    pub client_id: String,
    pub client_secret: String,
    pub token_key: TokenKey,
    /// The scope of the app's access tokens, such as `openid app`.
    pub app_scope: String,
    /// How long an app session lasts unused; each app token it gets moves its end that far ahead.
    #[serde(with = "humantime_serde")]
    pub session_idle: Duration,
}

/// Agent runs and the tokens they get.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Runs {
    /// The harness's Keycloak client, the only one that may get run tokens or end runs.
    pub harness_client_id: String,
    /// How long after it starts a run may still get tokens and call the hub.
    #[serde(with = "humantime_serde")]
    pub max_age: Duration,
    /// The Keycloak scopes each agent's runs get, such as `zumi = ["search", "browse"]`.
    pub scopes: BTreeMap<String, Vec<String>>,
}

/// Every setting of the Zumi API.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub app: App,
    pub observability: Observability,
    pub database: Database,
    pub auth: keycloak_auth::Config,
    pub harness: Harness,
    pub hub: Hub,
    pub search: Search,
    pub sign_in: SignIn,
    pub runs: Runs,
}

impl Config {
    fn problems(&self) -> Vec<&'static str> {
        let required = [
            ("app.host is required", &self.app.host),
            ("database.url is required", &self.database.url),
            (
                "database.schema_name is required",
                &self.database.schema_name,
            ),
            ("auth.realm is required", &self.auth.realm),
            ("auth.client_id is required", &self.auth.client_id),
            ("auth.client_secret is required", &self.auth.client_secret),
            ("harness.url is required", &self.harness.url),
            ("harness.audience is required", &self.harness.audience),
            ("hub.audience is required", &self.hub.audience),
            ("sign_in.client_id is required", &self.sign_in.client_id),
            (
                "sign_in.client_secret is required",
                &self.sign_in.client_secret,
            ),
            ("sign_in.app_scope is required", &self.sign_in.app_scope),
            (
                "runs.harness_client_id is required",
                &self.runs.harness_client_id,
            ),
            (
                "observability.service_name is required",
                &self.observability.service_name,
            ),
            ("search.exa_url is required", &self.search.exa_url),
            ("search.brave_url is required", &self.search.brave_url),
            ("search.openalex_url is required", &self.search.openalex_url),
            ("search.arxiv_url is required", &self.search.arxiv_url),
            ("search.github_url is required", &self.search.github_url),
            (
                "search.wikipedia_url is required",
                &self.search.wikipedia_url,
            ),
            (
                "search.stack_exchange_url is required",
                &self.search.stack_exchange_url,
            ),
        ];
        let contradictions = [
            (self.app.port == 0, "app.port must be positive"),
            (
                self.app.request_timeout.is_zero(),
                "app.request_timeout must be positive",
            ),
            (
                self.database.acquire_timeout.is_zero(),
                "database.acquire_timeout must be positive",
            ),
            (
                self.observability.tracing_enabled && self.observability.otlp_endpoint.is_empty(),
                "observability.otlp_endpoint is required when tracing is enabled",
            ),
            (
                self.harness.agents.is_empty(),
                "harness.agents must list at least one agent, such as zumi",
            ),
            (
                self.hub.allowed_hosts.is_empty(),
                "hub.allowed_hosts must list at least one host, such as localhost",
            ),
            (
                self.hub.max_tool_call_id_bytes == 0,
                "hub.max_tool_call_id_bytes must be positive",
            ),
            (
                !(1..=self.search.max_results).contains(&self.search.default_results),
                "search.default_results must be from 1 to search.max_results",
            ),
            (
                self.search.max_text_chars == 0,
                "search.max_text_chars must be positive",
            ),
            (
                self.search.timeout.is_zero(),
                "search.timeout must be positive",
            ),
            (
                self.sign_in.session_idle.is_zero(),
                "sign_in.session_idle must be positive",
            ),
            (self.runs.max_age.is_zero(), "runs.max_age must be positive"),
            (
                self.harness
                    .agents
                    .iter()
                    .any(|agent| !self.runs.scopes.contains_key(agent)),
                "runs.scopes must list every agent in harness.agents",
            ),
        ];
        required
            .into_iter()
            .map(|(problem, value)| (value.is_empty(), problem))
            .chain(contradictions)
            .filter_map(|(broken, problem)| broken.then_some(problem))
            .collect()
    }

    /// Reads `path`, then the `.env` next to it, then `ZUMI_API_*` variables, each overriding the
    /// one before; `ZUMI_API_APP__PORT` sets `[app] port`.
    ///
    /// # Errors
    ///
    /// Fails when a source can't be read, a setting is missing or malformed, or settings contradict
    /// each other.
    pub fn load(path: &Path) -> Result<Self, Error> {
        match dotenvy::from_path(path.with_file_name(".env")) {
            Err(error) if !error.not_found() => return Err(error.into()),
            _ => {}
        }
        let config: Self = Figment::from(Toml::file_exact(path))
            .merge(Env::prefixed("ZUMI_API_").split("__"))
            .extract()
            .map_err(Box::new)?;
        let problems = config.problems();
        if problems.is_empty() {
            Ok(config)
        } else {
            Err(Error::Contradictory(problems))
        }
    }
}
