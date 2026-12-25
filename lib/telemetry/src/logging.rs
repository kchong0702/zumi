use tracing::Subscriber;
use tracing_subscriber::{
    EnvFilter, Layer,
    filter::{Directive, ParseError},
    fmt,
    registry::LookupSpan,
};

use crate::config::LogFormat;

pub(crate) fn filter(level: &str, disabled_log_targets: &[&str]) -> Result<EnvFilter, ParseError> {
    disabled_log_targets
        .iter()
        .try_fold(EnvFilter::try_new(level)?, |acc, target| {
            let off: Directive = format!("{target}=off").parse()?;
            Ok(acc.add_directive(off))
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

#[cfg(test)]
mod tests {
    use super::filter;
    use crate::error::Error;

    #[test]
    fn a_disabled_target_stays_off_whatever_the_level() {
        let filter = filter("trace,noisy=debug", &["noisy"]).unwrap();

        assert!(filter.to_string().contains("noisy=off"), "{filter}");
    }

    #[test]
    fn refuses_a_level_that_is_not_a_filter() {
        let error = Error::from(filter("info=loud", &[]).unwrap_err());

        assert_eq!(
            error.to_string(),
            "`log_level` or `trace_level` is not a valid filter"
        );
    }
}
