mod error;

use std::{collections::BTreeMap, path::Path, time::Duration};

use base64::{Engine, prelude::BASE64_STANDARD};
use figment::{
    Figment,
    providers::{Env, Format, Toml},
};
use serde::{Deserialize, Deserializer, de};

pub use error::Error;

pub use crate::search::{Brave, Exa, Provider, Rerank, RerankApi, Searxng, SiteApis, Tavily};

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

/// Which web search providers are asked and in what order, each one's settings, the reranker and
/// the limits on results.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Search {
    /// The providers asked, one after another until one answers.
    pub order: Vec<Provider>,
    pub exa: Exa,
    pub tavily: Tavily,
    pub brave: Brave,
    pub searxng: Searxng,
    pub site_apis: SiteApis,
    pub rerank: Rerank,
    /// Results a search returns when the caller asks for no number.
    pub default_results: u8,
    /// Most results a caller may ask for.
    pub max_results: u8,
    /// Most characters of each result's snippet the caller sees, the rest cut.
    pub max_text_chars: usize,
    /// Bounds each request to a search provider, from connecting to the last byte.
    #[serde(with = "humantime_serde")]
    pub timeout: Duration,
}

impl Search {
    fn problems(&self) -> impl Iterator<Item = (bool, &'static str)> {
        let required = [
            ("search.exa.url is required", &self.exa.url),
            ("search.tavily.url is required", &self.tavily.url),
            ("search.brave.url is required", &self.brave.url),
            (
                "search.site_apis.openalex_url is required",
                &self.site_apis.openalex_url,
            ),
            (
                "search.site_apis.arxiv_url is required",
                &self.site_apis.arxiv_url,
            ),
            (
                "search.site_apis.github_url is required",
                &self.site_apis.github_url,
            ),
            (
                "search.site_apis.wikipedia_url is required",
                &self.site_apis.wikipedia_url,
            ),
            (
                "search.site_apis.stack_exchange_url is required",
                &self.site_apis.stack_exchange_url,
            ),
        ];
        let contradictions = [
            (
                !(1..=self.max_results).contains(&self.default_results),
                "search.default_results must be from 1 to search.max_results",
            ),
            (
                self.max_text_chars == 0,
                "search.max_text_chars must be positive",
            ),
            (self.timeout.is_zero(), "search.timeout must be positive"),
            (
                self.order.is_empty(),
                "search.order must list at least one provider, such as site_apis",
            ),
            (
                self.exa.highlight_chars == 0,
                "search.exa.highlight_chars must be positive",
            ),
            (
                self.rerank.depth < self.max_results,
                "search.rerank.depth must be at least search.max_results",
            ),
            (
                self.rerank.depth > 20,
                "search.rerank.depth must be at most 20, the most results Tavily and Brave return",
            ),
            (
                matches!(self.rerank.api, RerankApi::Cohere) && self.rerank.model.is_empty(),
                "search.rerank.model must be set for the cohere API",
            ),
            (
                self.rerank.max_chars == 0,
                "search.rerank.max_chars must be positive",
            ),
            (
                self.rerank.timeout.is_zero(),
                "search.rerank.timeout must be positive",
            ),
        ];
        required
            .into_iter()
            .map(|(problem, value)| (value.is_empty(), problem))
            .chain(contradictions)
    }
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
            .chain(self.search.problems())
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
