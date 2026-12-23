use std::{num::NonZeroU16, time::Duration};

use zumi_api::{
    config::{App, Environment, LogFormat, Observability},
    telemetry::Telemetry,
};

#[test]
fn starts_and_stops_with_tracing_on() {
    let app = App {
        env: Environment::Dev,
        host: "127.0.0.1".parse().unwrap(),
        port: NonZeroU16::MIN,
        request_timeout: Duration::from_secs(5),
        shutdown_timeout: Duration::from_secs(5),
    };

    let observability = Observability {
        service_name: "zumi-api".into(),
        log_level: "info".into(),
        log_format: LogFormat::Text,
        tracing_enabled: true,
        trace_level: "info".into(),
        otlp_endpoint: "http://127.0.0.1:9".parse().unwrap(),
    };

    Telemetry::init(&app, &observability).unwrap().shutdown();
}
