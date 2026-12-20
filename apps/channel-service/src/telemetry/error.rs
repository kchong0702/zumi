/// Why logging or tracing could not start.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    #[error("observability.log_level is not a valid filter: {0}")]
    Filter(#[from] tracing_subscriber::filter::ParseError),
    #[error("could not build the OTLP exporter: {0}")]
    Exporter(#[from] opentelemetry_otlp::ExporterBuildError),
    #[error("could not install the subscriber: {0}")]
    Install(#[from] tracing_subscriber::util::TryInitError),
}
