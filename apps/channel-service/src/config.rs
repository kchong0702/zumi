mod error;

use std::{num::NonZeroUsize, path::Path, time::Duration};

use figment::{
    Figment,
    providers::{Env, Format, Toml},
};
use serde::Deserialize;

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

/// Where the server listens and how long it waits.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct App {
    pub env: Environment,
    /// Reported by `/health` and on traces.
    pub version: String,
    pub host: String,
    pub port: u16,
    /// Bounds connecting to Keycloak and the harness.
    #[serde(with = "humantime_serde")]
    pub header_timeout: Duration,
    /// Bounds stopping the relays after the server stops.
    #[serde(with = "humantime_serde")]
    pub shutdown_timeout: Duration,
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
    /// Sends traces over OTLP HTTP to `otlp_endpoint`.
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
}

/// Where the harness is and which agent runs the app's messages.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Harness {
    pub url: String,
    pub agent: String,
    /// The audience of the token exchanged for each harness call.
    pub audience: String,
    /// Drops a run's stream after this long without a byte, pings included.
    #[serde(with = "humantime_serde")]
    pub idle_timeout: Duration,
    pub max_event_bytes: NonZeroUsize,
    /// Bounds asking the harness to cancel a run, token exchange included.
    #[serde(with = "humantime_serde")]
    pub cancel_timeout: Duration,
}

/// How a dropped run stream is reconnected and how often progress is written.
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Relay {
    #[serde(with = "humantime_serde")]
    pub reconnect_initial: Duration,
    /// The longest wait between reconnects, before jitter.
    #[serde(with = "humantime_serde")]
    pub reconnect_max: Duration,
    /// Ends the run as an error after this long without a new event.
    #[serde(with = "humantime_serde")]
    pub give_up_after: Duration,
    /// The shortest time between two writes of a run's last relayed event.
    #[serde(with = "humantime_serde")]
    pub persist_interval: Duration,
}

/// The app socket.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WebSocket {
    /// The `Origin` headers a socket may come from, such as `tauri://localhost`.
    pub allowed_origins: Vec<String>,
    /// How long a socket without an `Authorization` header has to send its auth message.
    #[serde(with = "humantime_serde")]
    pub auth_timeout: Duration,
    /// How many messages may wait for a socket before it is closed as too slow.
    pub send_buffer: NonZeroUsize,
    #[serde(with = "humantime_serde")]
    pub write_timeout: Duration,
    #[serde(with = "humantime_serde")]
    pub ping_interval: Duration,
    /// How many sockets may wait for their auth message at once.
    pub max_unauthenticated: NonZeroUsize,
}

/// Every setting of the channel service.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub app: App,
    pub observability: Observability,
    pub database: Database,
    pub auth: keycloak_auth::Config,
    pub harness: Harness,
    pub relay: Relay,
    pub websocket: WebSocket,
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
            ("harness.agent is required", &self.harness.agent),
            ("harness.audience is required", &self.harness.audience),
            (
                "observability.service_name is required",
                &self.observability.service_name,
            ),
        ];
        let positive = [
            (
                "app.header_timeout must be positive",
                self.app.header_timeout,
            ),
            (
                "app.shutdown_timeout must be positive",
                self.app.shutdown_timeout,
            ),
            (
                "harness.idle_timeout must be positive",
                self.harness.idle_timeout,
            ),
            (
                "harness.cancel_timeout must be positive",
                self.harness.cancel_timeout,
            ),
            (
                "relay.reconnect_initial must be positive",
                self.relay.reconnect_initial,
            ),
            (
                "relay.reconnect_max must be positive",
                self.relay.reconnect_max,
            ),
            (
                "relay.give_up_after must be positive",
                self.relay.give_up_after,
            ),
            (
                "relay.persist_interval must be positive",
                self.relay.persist_interval,
            ),
            (
                "websocket.auth_timeout must be positive",
                self.websocket.auth_timeout,
            ),
            (
                "websocket.write_timeout must be positive",
                self.websocket.write_timeout,
            ),
            (
                "websocket.ping_interval must be positive",
                self.websocket.ping_interval,
            ),
        ];
        let contradictions = [
            (self.app.port == 0, "app.port must be positive"),
            (
                self.observability.tracing_enabled && self.observability.otlp_endpoint.is_empty(),
                "observability.otlp_endpoint is required when tracing is enabled",
            ),
            (
                self.relay.reconnect_max < self.relay.reconnect_initial,
                "relay.reconnect_max must not be shorter than relay.reconnect_initial",
            ),
            (
                self.relay.give_up_after <= self.relay.reconnect_initial,
                "relay.give_up_after must be longer than relay.reconnect_initial",
            ),
            (
                self.websocket.ping_interval <= self.websocket.write_timeout,
                "websocket.ping_interval must be longer than websocket.write_timeout",
            ),
            (
                self.websocket.allowed_origins.is_empty(),
                "websocket.allowed_origins must list at least one origin, such as tauri://localhost",
            ),
        ];
        required
            .into_iter()
            .map(|(problem, value)| (value.is_empty(), problem))
            .chain(positive.map(|(problem, duration)| (duration.is_zero(), problem)))
            .chain(contradictions)
            .filter_map(|(broken, problem)| broken.then_some(problem))
            .collect()
    }

    /// Reads `path`, then the `.env` next to it, then `ZUMI_CHANNEL_*` variables, each overriding
    /// the one before; `ZUMI_CHANNEL_APP__PORT` sets `[app] port`.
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
            .merge(Env::prefixed("ZUMI_CHANNEL_").split("__"))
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
