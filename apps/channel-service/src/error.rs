use crate::{config, telemetry};

/// Why the service could not start, migrate or serve.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("{0}")]
    Config(#[from] config::Error),
    #[error("{0}")]
    Telemetry(#[from] telemetry::Error),
    #[error("could not build the Keycloak client: {0}")]
    Keycloak(#[from] keycloak_auth::ConfigError),
    #[error("could not build the HTTP client: {0}")]
    Http(#[from] reqwest::Error),
    #[error("database.url is invalid: {0}")]
    Database(#[from] sqlx::Error),
    #[error("could not migrate: {0}")]
    Migrate(#[from] sqlx::migrate::MigrateError),
    #[error("could not serve: {0}")]
    Serve(#[from] std::io::Error),
    #[error("unknown command: run with no arguments, migrate, or migrate down")]
    Usage,
}
