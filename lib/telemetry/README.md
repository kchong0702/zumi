# telemetry

A Rust crate that sets up logs, traces and metrics the same way in the channel service and the Zumi API, and keeps one trace across them and the harness.

## Using it

```toml
telemetry = { path = "../../lib/telemetry" }
```

Start it once in `main`, before anything logs, and call `shutdown` last so the final traces and metrics are sent.

```rust
let telemetry = Telemetry::init(
    &config.observability,
    &Service {
        version: env!("CARGO_PKG_VERSION"),
        environment: config.app.env.as_str(),
        disabled_log_targets: &[],
    },
)?;
let result = server::serve(config).await;
telemetry.shutdown();
```

- **Logs.** `tracing` events go to stderr as JSON or text, filtered by `log_level`. `disabled_log_targets` names the log targets that stay off whatever the level.
- **Traces.** With `tracing_enabled`, spans at `trace_level` and above go over OTLP HTTP to `<otlp_endpoint>/v1/traces`, whatever the log level. Request spans are `info`, so a stricter level drops them, and requests no longer join their caller's trace.
- **Metrics.** With `metrics_enabled`, metrics go to `<otlp_endpoint>/v1/metrics` once a minute. `http_metrics()` is the layer that records how long each HTTP request took and how large it was.
- **One trace across services.** `OtelAxumLayer` makes the span of an incoming request and records its method, route, path, query string, user agent and status. Log lines written during the request carry them too, so never put a secret in a query string. A request with a W3C [`traceparent`](https://www.w3.org/TR/trace-context/) header joins the caller's trace, and one without it starts a trace. Send `trace_headers()` on a call to another Zumi service, so that service joins too. It is empty when tracing is off. Don't send it to other companies' services.

```rust
Router::new()
    .route("/health", get(health))
    .layer(http_metrics())
    .layer(OtelAxumLayer::default())
```

Add `OtelAxumLayer` after `http_metrics()`, as here. The other way round, the metrics layer hides the caller's trace and the request's span is dropped.

A gRPC server adds `OtelGrpcLayer` instead. It names the span after the called method, such as `agent_runtime.run.v1.RunService/CreateRun`, and joins the caller's trace in the same way.

```rust
Server::builder()
    .layer(OtelGrpcLayer::default())
    .add_service(RunsServer::new(runs))
```

`Config` deserializes from the service's settings: `service_name`, `log_level`, `log_format` (`json` or `text`), `tracing_enabled`, `trace_level`, `metrics_enabled` and `otlp_endpoint`.

## Checks

```bash
pnpm exec nx run telemetry:test
```

```bash
pnpm exec nx run telemetry:lint
```

## Layout

The code follows [the Rust coding guidelines](../../apps/channel-service/docs/development/coding-guidelines.md).

| Path                 | What it holds                                                                    |
| -------------------- | -------------------------------------------------------------------------------- |
| `src/telemetry.rs`   | `Telemetry`, which starts everything and sends what is left when it stops        |
| `src/config.rs`      | `Config`, the crate's settings                                                   |
| `src/error.rs`       | `Error`, why telemetry could not start                                           |
| `src/logging.rs`     | The log filter and the JSON or text output                                       |
| `src/trace.rs`       | Sending traces                                                                   |
| `src/metrics.rs`     | Sending metrics, and the HTTP metrics layer                                      |
| `src/propagation.rs` | Writing `traceparent` on calls to other services                                 |
| `tests/integration/` | One test program, one file per feature                                           |
| `tests/export.rs`    | Sends to a fake collector; a program of its own because it sets the global state |

## Libraries

| Need                   | Library                                                               | Also considered                                                                                   |
| ---------------------- | --------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| Traces                 | `tracing-opentelemetry`, `opentelemetry-otlp`                         | `init-tracing-opentelemetry`, which reads its settings from the environment instead of the config |
| Request spans          | `axum-tracing-opentelemetry`                                          | `tower-http`'s `TraceLayer` with a span function of our own                                       |
| gRPC request spans     | `tonic-tracing-opentelemetry`, from the same project                  | A tonic interceptor of our own that reads `traceparent`                                           |
| Outgoing `traceparent` | `opentelemetry-http` with the SDK's `TraceContextPropagator`          | `reqwest-tracing`, which doesn't support OpenTelemetry 0.33 yet                                   |
| HTTP metrics           | `opentelemetry-instrumentation-tower`, from the OpenTelemetry project | `axum-otel-metrics`; `axum-prometheus`, which is scraped instead of sending to the collector      |
