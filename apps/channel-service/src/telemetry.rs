use anyhow::Context;
use opentelemetry::{KeyValue, trace::TracerProvider};
use opentelemetry_otlp::{SpanExporter, WithExportConfig};
use opentelemetry_sdk::{Resource, trace::SdkTracerProvider};
use tracing_subscriber::{EnvFilter, Layer, layer::SubscriberExt, util::SubscriberInitExt};

use crate::config::{App, LogFormat, Observability};

pub struct Telemetry {
    tracer: Option<SdkTracerProvider>,
}

impl Telemetry {
    pub fn init(app: &App, observability: &Observability) -> anyhow::Result<Self> {
        let filter = EnvFilter::try_new(&observability.log_level)
            .context("observability.log_level is not a valid filter")?;
        let provider = if observability.tracing_enabled {
            let exporter = SpanExporter::builder()
                .with_http()
                .with_endpoint(format!(
                    "{}/v1/traces",
                    observability.otlp_endpoint.as_str().trim_end_matches('/')
                ))
                .build()
                .context("failed to build the OTLP exporter")?;
            let resource = Resource::builder()
                .with_service_name(observability.service_name.clone())
                .with_attributes([
                    KeyValue::new("service.version", env!("CARGO_PKG_VERSION")),
                    KeyValue::new("deployment.environment.name", app.env.as_str()),
                ])
                .build();
            Some(
                SdkTracerProvider::builder()
                    .with_batch_exporter(exporter)
                    .with_resource(resource)
                    .build(),
            )
        } else {
            None
        };
        let logs = match observability.log_format {
            LogFormat::Json => tracing_subscriber::fmt::layer()
                .json()
                .with_writer(std::io::stderr)
                .boxed(),
            LogFormat::Text => tracing_subscriber::fmt::layer()
                .with_writer(std::io::stderr)
                .boxed(),
        };
        let traces = provider.as_ref().map(|provider| {
            tracing_opentelemetry::layer().with_tracer(provider.tracer("channel-service"))
        });
        tracing_subscriber::registry()
            .with(filter)
            .with(logs)
            .with(traces)
            .try_init()?;
        Ok(Self { tracer: provider })
    }

    pub fn shutdown(self) {
        if let Some(Err(error)) = self.tracer.map(|provider| provider.shutdown()) {
            tracing::warn!(%error, "could not flush traces");
        }
    }
}
