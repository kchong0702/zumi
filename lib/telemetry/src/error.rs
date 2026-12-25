use opentelemetry_otlp::ExporterBuildError;
use tracing_subscriber::{filter::ParseError, util::TryInitError};

#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("the log level is not a valid filter")]
    LogLevel(#[from] ParseError),
    #[error("failed to build the OTLP exporter")]
    Exporter(#[from] ExporterBuildError),
    #[error("telemetry has already started")]
    AlreadyStarted(#[from] TryInitError),
}
