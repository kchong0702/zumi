use axum::{Router, body::Body, http::Request, routing::get};
use opentelemetry::{global, trace::TracerProvider};
use opentelemetry_sdk::{
    propagation::TraceContextPropagator,
    trace::{InMemorySpanExporter, SdkTracerProvider, SpanData},
};
use telemetry::{request_span, trace_headers};
use tower::ServiceExt;
use tower_http::trace::TraceLayer;
use tracing::instrument::WithSubscriber;
use tracing_subscriber::layer::SubscriberExt;

const TRACE: &str = "4bf92f3577b34da6a3ce929d0e0e4736";
const CALLER: &str = "00f067aa0ba902b7";

async fn sent_headers() -> String {
    trace_headers()
        .get("traceparent")
        .map_or_default(|header| header.to_str().unwrap().to_owned())
}

async fn answer(request: Request<Body>) -> (String, SpanData) {
    global::set_text_map_propagator(TraceContextPropagator::new());

    let exporter = InMemorySpanExporter::default();
    let provider = SdkTracerProvider::builder()
        .with_simple_exporter(exporter.clone())
        .build();

    let subscriber = tracing_subscriber::registry()
        .with(tracing_opentelemetry::layer().with_tracer(provider.tracer("test")));

    let router = Router::new()
        .route("/runs/{id}", get(sent_headers))
        .layer(TraceLayer::new_for_http().make_span_with(request_span));

    let response = router
        .oneshot(request)
        .with_subscriber(subscriber)
        .await
        .unwrap();

    let body = axum::body::to_bytes(response.into_body(), usize::MAX)
        .await
        .unwrap();

    let [span] = exporter.get_finished_spans().unwrap().try_into().unwrap();

    (String::from_utf8(body.to_vec()).unwrap(), span)
}

#[tokio::test]
async fn a_request_joins_the_callers_trace_and_passes_it_on() {
    let request = Request::get("/runs/7")
        .header("traceparent", format!("00-{TRACE}-{CALLER}-01"))
        .body(Body::empty())
        .unwrap();

    let (sent, span) = answer(request).await;

    assert_eq!(span.name, "GET /runs/{id}");
    assert_eq!(span.span_context.trace_id().to_string(), TRACE);
    assert_eq!(span.parent_span_id.to_string(), CALLER);
    assert_eq!(
        sent,
        format!("00-{TRACE}-{}-01", span.span_context.span_id())
    );
}

#[tokio::test]
async fn a_request_without_a_trace_starts_one() {
    let request = Request::get("/runs/7").body(Body::empty()).unwrap();

    let (sent, span) = answer(request).await;

    assert!(!span.parent_span_is_remote);
    assert!(sent.contains(&span.span_context.trace_id().to_string()));
}

#[test]
fn nothing_is_sent_outside_a_trace() {
    assert!(trace_headers().is_empty());
}
