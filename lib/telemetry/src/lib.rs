mod config;
mod error;
mod logging;
mod metrics;
mod propagation;
mod trace;

use opentelemetry::{KeyValue, global, trace::TracerProvider};
use opentelemetry_sdk::{
    Resource, metrics::SdkMeterProvider, propagation::TraceContextPropagator,
    trace::SdkTracerProvider,
};
use tracing_subscriber::{Layer, layer::SubscriberExt, util::SubscriberInitExt};

pub use config::{Config, LogFormat};
pub use error::Error;
pub use logging::filter;
pub use metrics::http_metrics;
pub use propagation::{request_span, trace_headers};

const SPAN_LEVEL: &str = "info";

pub struct Service<'a> {
    pub version: &'static str,
    pub environment: &'static str,
    pub silenced: &'a [&'a str],
}

pub struct Telemetry {
    tracer: Option<SdkTracerProvider>,
    meter: Option<SdkMeterProvider>,
}

impl Telemetry {
    pub fn init(config: &Config, service: &Service<'_>) -> Result<Self, Error> {
        let resource = Resource::builder()
            .with_service_name(config.service_name.clone())
            .with_attributes([
                KeyValue::new("service.version", service.version),
                KeyValue::new("deployment.environment.name", service.environment),
            ])
            .build();
        let tracer = config
            .tracing_enabled
            .then(|| trace::provider(config, resource.clone()))
            .transpose()?;
        let meter = config
            .metrics_enabled
            .then(|| metrics::provider(config, resource))
            .transpose()?;
        let logs = logging::layer(config.log_format)
            .with_filter(filter(&config.log_level, service.silenced)?);
        let spans = filter(SPAN_LEVEL, service.silenced)?;
        let spans = tracer.as_ref().map(|provider| {
            tracing_opentelemetry::layer()
                .with_tracer(provider.tracer(config.service_name.clone()))
                .with_filter(spans)
        });
        tracing_subscriber::registry()
            .with(logs)
            .with(spans)
            .try_init()?;
        if tracer.is_some() {
            global::set_text_map_propagator(TraceContextPropagator::new());
        }
        if let Some(provider) = &meter {
            global::set_meter_provider(provider.clone());
        }
        Ok(Self { tracer, meter })
    }

    pub fn shutdown(self) {
        if let Some(Err(error)) = self.meter.map(|provider| provider.shutdown()) {
            tracing::warn!(%error, "could not flush metrics");
        }
        if let Some(Err(error)) = self.tracer.map(|provider| provider.shutdown()) {
            tracing::warn!(%error, "could not flush traces");
        }
    }
}
