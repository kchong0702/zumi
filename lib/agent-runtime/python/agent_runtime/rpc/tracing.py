from opentelemetry import propagate


def traceparent() -> tuple[tuple[str, str], ...]:
    """The call metadata that carries the current OpenTelemetry span"""
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return tuple(carrier.items())
