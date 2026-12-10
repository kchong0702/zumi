mod error;

use opentelemetry::{KeyValue, trace::TracerProvider};
use opentelemetry_otlp::{SpanExporter, WithExportConfig};
use opentelemetry_sdk::{Resource, trace::SdkTracerProvider};
use tracing_subscriber::{EnvFilter, Layer, layer::SubscriberExt, util::SubscriberInitExt};

use crate::config::{App, LogFormat, Observability};

pub use error::Error;

/// The installed logging and optional tracing, flushed by [`Telemetry::shutdown`].
pub struct Telemetry {
    tracer: Option<SdkTracerProvider>,
}

impl Telemetry {
    /// Writes JSON or text logs to stderr and, when enabled, sends traces over OTLP HTTP.
    ///
    /// # Errors
    ///
    /// Fails when the log filter is invalid, the exporter can't be built, or a subscriber is
    /// already installed.
    pub fn init(app: &App, observability: &Observability) -> Result<Self, Error> {
        let filter = EnvFilter::try_new(&observability.log_level)?;
        let provider = if observability.tracing_enabled {
            let exporter = SpanExporter::builder()
                .with_http()
                .with_endpoint(format!("{}/v1/traces", observability.otlp_endpoint))
                .build()?;
            let resource = Resource::builder()
                .with_service_name(observability.service_name.clone())
                .with_attributes([
                    KeyValue::new("service.version", app.version.clone()),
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
            tracing_opentelemetry::layer().with_tracer(provider.tracer("zumi-api"))
        });
        tracing_subscriber::registry()
            .with(filter)
            .with(logs)
            .with(traces)
            .try_init()?;
        Ok(Self { tracer: provider })
    }

    /// Sends the spans still waiting and stops the exporter.
    pub fn shutdown(self) {
        if let Some(Err(error)) = self.tracer.map(|provider| provider.shutdown()) {
            tracing::warn!(%error, "could not flush traces");
        }
    }
}
