# Harness architecture

The harness will serve Zumi's agents over HTTP. For now it is the app that starts: settings, a health check, logging, tracing and metrics. Follow [the coding guidelines](../development/coding-guidelines.md) for the code itself, and [running the harness](../development/getting-started.md) to start it.

## Layers

| Folder               | Holds                                                 |
| -------------------- | ----------------------------------------------------- |
| `src/app`            | The FastAPI app                                       |
| `src/core`           | Settings, read from `config.toml` and the environment |
| `src/infrastructure` | Logging, tracing and metrics in `observability/`      |

## Observability

`src/infrastructure/observability` follows renderverse's ezcareer-harness. `configure_logging` sends structlog and standard library logs, uvicorn's included, to stderr, as JSON lines or console text (`[observability] log_format`), each with the service and environment, cutting any field longer than 1000 characters. With `tracing_enabled` and `metrics_enabled`, traces and metrics go over OTLP HTTP to `otlp_endpoint`, which is the collector in Docker, and `instrumentations = ["langchain"]` traces every LangChain and LangGraph run through OpenInference, hiding what `[observability.trace_redaction]` says. The app flushes traces and metrics when it stops.

## Settings

`config.toml` holds every setting. Environment variables with the `ZUMI_HARNESS_` prefix override it, and `__` separates nested names, such as `ZUMI_HARNESS_APP__PORT`. Secrets live only in `.env`, which git ignores.
