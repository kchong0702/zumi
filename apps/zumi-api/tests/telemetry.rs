use telemetry::{Config, LogFormat, Service, Telemetry};
use zumi_api::DISABLED_LOG_TARGETS;

#[test]
fn starts_and_stops_with_tracing_and_metrics_on() {
    let config = Config {
        service_name: "zumi-api".into(),
        log_level: "info".into(),
        log_format: LogFormat::Text,
        tracing_enabled: true,
        trace_level: "info".into(),
        metrics_enabled: true,
        otlp_endpoint: "http://127.0.0.1:9".parse().unwrap(),
    };

    let service = Service {
        version: "1",
        environment: "dev",
        disabled_log_targets: DISABLED_LOG_TARGETS,
    };

    Telemetry::init(&config, &service).unwrap().shutdown();
}
