"""Observability: structured logs, a scrapeable ``/metrics``, and a per-request trace.

Roadmap **I-13** — *"structured logs with correlation ids, a ``/metrics`` endpoint,
and the chat path traced end to end"*.  The acceptance criterion it answers is:

    A single request is traceable by correlation id across web → query → LLM;
    ``/metrics`` exposes request counts and latencies

The pieces, and why each one exists
-----------------------------------
* :mod:`~spotify_ai.observability.correlation` — one accessor for the correlation
  id that ``api/errors.py`` (roadmap I-5) already mints and stamps per request.
  Nothing here mints a second id: a request has exactly one, and every layer
  reads the same one.
* :mod:`~spotify_ai.observability.metrics` — counters and latency histograms,
  rendered in the Prometheus text exposition format.  Hand-rolled on purpose:
  the app is deployed to Cloud Run, a scraper is the owner's job, and pulling a
  client library into every install for four metric families is not worth it.
* :mod:`~spotify_ai.observability.tracing` — an in-process span recorder keyed by
  correlation id.  It is not OpenTelemetry: it holds the last few hundred spans
  so ``GET /api/system/trace/{correlation_id}`` can answer *"what did this
  request actually do"* — which is the question an alert (roadmap A-9) leaves
  behind.  A deployment that adds a real tracing backend replaces this, and the
  instrumented call sites do not change.
* :mod:`~spotify_ai.observability.logging` — one structured (JSON) line per
  event, every line carrying the correlation id, switched on with
  ``LOG_FORMAT=json``; the default stays the text format every reader of these
  logs already knows.
* :mod:`~spotify_ai.observability.middleware` — two series and one log line per
  request, plus the root ``http.request`` span.
* :mod:`~spotify_ai.observability.instruments` — the three places the process
  reaches outside itself: the database (every statement, through SQLAlchemy
  events), the LLM, and the chat turn that ties them together.
* :mod:`~spotify_ai.observability.routes` — ``GET /metrics``,
  ``GET /api/system/traces`` and ``GET /api/system/trace/{correlation_id}``.

Deployment half, stated rather than faked
-----------------------------------------
Nothing here is wired to a scraper, a dashboard or an alerting rule: this item
owns the *emission*, and pointing a scraper at ``/metrics`` is the owner's
deployment step.  Note that ``/metrics`` is behind the session gate
(``api/session.py``): it answers without a session only where the gate is off
(the local default), and otherwise needs ``X-API-Key`` or a session cookie —
``SESSION_EXEMPT_PATHS`` is asserted exactly by ``tests/test_session_auth.py``,
so exempting it is a deliberate decision, not an accident.
"""

from spotify_ai.observability.correlation import (
    CORRELATION_ID_HEADER,
    current_correlation_id,
    ensure_correlation_id,
    get_correlation_id,
)
from spotify_ai.observability.logging import (
    JsonLogFormatter,
    configure_structured_logging,
    log_event,
    structured_logging_enabled,
)
from spotify_ai.observability.metrics import (
    MetricsRegistry,
    global_metrics,
)
from spotify_ai.observability.middleware import (
    RequestObservabilityMiddleware,
    add_request_observability,
)
from spotify_ai.observability.tracing import (
    Span,
    SpanHandle,
    SpanRecorder,
    global_traces,
    record_span,
    span,
)

__all__ = [
    "CORRELATION_ID_HEADER",
    "JsonLogFormatter",
    "MetricsRegistry",
    "RequestObservabilityMiddleware",
    "Span",
    "SpanHandle",
    "SpanRecorder",
    "add_request_observability",
    "configure_structured_logging",
    "current_correlation_id",
    "ensure_correlation_id",
    "get_correlation_id",
    "global_metrics",
    "global_traces",
    "log_event",
    "record_span",
    "span",
    "structured_logging_enabled",
]
