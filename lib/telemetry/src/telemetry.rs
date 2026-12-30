use opentelemetry::{KeyValue, global, trace::TracerProvider};
use opentelemetry_sdk::{
    Resource, metrics::SdkMeterProvider, propagation::TraceContextPropagator,
    trace::SdkTracerProvider,
};
use tracing_subscriber::{Layer, layer::SubscriberExt, util::SubscriberInitExt};

use crate::{config::Config, error::Error, logging, metrics, tls, trace};

pub struct Service<'a> {
    pub version: &'static str,
    pub environment: &'static str,
    pub disabled_log_targets: &'a [&'a str],
}

pub struct Telemetry {
    tracer: Option<SdkTracerProvider>,
    meter: Option<SdkMeterProvider>,
}

impl Telemetry {
    pub fn init(config: &Config, service: &Service<'_>) -> Result<Self, Error> {
        if config.tracing_enabled || config.metrics_enabled {
            tls::install_provider();
        }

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

        let logs = logging::layer(config.log_format).with_filter(logging::filter(
            &config.log_level,
            service.disabled_log_targets,
        )?);

        let spans = logging::filter(&config.trace_level, service.disabled_log_targets)?;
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
