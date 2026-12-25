use tracing::Subscriber;
use tracing_subscriber::{
    EnvFilter, Layer,
    filter::{Directive, ParseError},
    fmt,
    registry::LookupSpan,
};

use crate::config::LogFormat;

pub fn filter(level: &str, disabled_log_targets: &[&str]) -> Result<EnvFilter, ParseError> {
    disabled_log_targets
        .iter()
        .try_fold(EnvFilter::try_new(level)?, |filter, target| {
            let off: Directive = format!("{target}=off").parse()?;
            Ok(filter.add_directive(off))
        })
}

pub(crate) fn layer<S>(format: LogFormat) -> Box<dyn Layer<S> + Send + Sync>
where
    S: Subscriber + for<'span> LookupSpan<'span>,
{
    let layer = fmt::layer().with_writer(std::io::stderr);

    match format {
        LogFormat::Json => layer.json().boxed(),
        LogFormat::Text => layer.boxed(),
    }
}
