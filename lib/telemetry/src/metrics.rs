use opentelemetry_instrumentation_tower::http::server::Layer;
use opentelemetry_otlp::{ExporterBuildError, MetricExporter, WithExportConfig};
use opentelemetry_sdk::{Resource, metrics::SdkMeterProvider};

use crate::config::Config;

pub(crate) fn provider(
    config: &Config,
    resource: Resource,
) -> Result<SdkMeterProvider, ExporterBuildError> {
    let exporter = MetricExporter::builder()
        .with_http()
        .with_endpoint(config.endpoint("metrics"))
        .build()?;

    Ok(SdkMeterProvider::builder()
        .with_periodic_exporter(exporter)
        .with_resource(resource)
        .build())
}

#[must_use]
pub fn http_metrics() -> Layer {
    Layer::new()
}
