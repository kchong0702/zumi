use std::collections::HashSet;

use axum::{
    Router,
    body::{Body, Bytes},
    http::{Request, Uri},
    routing::{get, post},
};
use telemetry::{Config, LogFormat, Service, Telemetry, http_metrics, request_span};
use tokio::{net::TcpListener, sync::mpsc};
use tower::ServiceExt;
use tower_http::trace::TraceLayer;

#[tokio::test(flavor = "multi_thread")]
async fn sends_traces_and_metrics_before_it_stops() {
    let (sender, mut received) = mpsc::unbounded_channel();
    let collector = Router::new().fallback(post(async move |uri: Uri, body: Bytes| {
        let named = String::from_utf8_lossy(&body).contains("GET /runs/{id}")
            || String::from_utf8_lossy(&body).contains("http.server.request.duration");
        sender.send((uri.path().to_owned(), named)).unwrap();
    }));

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let endpoint = format!("http://{}/", listener.local_addr().unwrap());

    tokio::spawn(async move { axum::serve(listener, collector).await });

    let config = Config {
        service_name: "test".into(),
        log_level: "off".into(),
        log_format: LogFormat::Text,
        tracing_enabled: true,
        trace_level: "info".into(),
        metrics_enabled: true,
        otlp_endpoint: endpoint.parse().unwrap(),
    };

    let service = Service {
        version: "1",
        environment: "dev",
        disabled_log_targets: &[],
    };

    let telemetry = Telemetry::init(&config, &service).unwrap();
    Router::new()
        .route("/runs/{id}", get(async || ()))
        .layer(TraceLayer::new_for_http().make_span_with(request_span))
        .layer(http_metrics())
        .oneshot(Request::get("/runs/7").body(Body::empty()).unwrap())
        .await
        .unwrap();
    tokio::task::spawn_blocking(|| telemetry.shutdown())
        .await
        .unwrap();

    received.close();

    let mut seen = HashSet::new();
    while let Some(export) = received.recv().await {
        seen.insert(export);
    }

    assert_eq!(
        seen,
        HashSet::from([
            ("/v1/traces".to_owned(), true),
            ("/v1/metrics".to_owned(), true)
        ])
    );
}
