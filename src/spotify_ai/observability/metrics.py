"""Counters and latency histograms, rendered for a scraper (roadmap I-13).

The shape is the one Prometheus scrapes — text exposition format ``0.0.4`` —
because that is what every monitoring stack reads without a code change:

    # HELP spotify_http_requests_total Requests handled, by method, route and status.
    # TYPE spotify_http_requests_total counter
    spotify_http_requests_total{method="GET",route="/health",status="200"} 12

    # HELP spotify_http_request_duration_seconds ...
    # TYPE spotify_http_request_duration_seconds histogram
    spotify_http_request_duration_seconds_bucket{method="GET",route="/health",le="0.005"} 3
    …
    spotify_http_request_duration_seconds_sum{method="GET",route="/health"} 0.041
    spotify_http_request_duration_seconds_count{method="GET",route="/health"} 12

Why no client library
---------------------
Four metric families, one process, one format string: a dependency whose whole
job here would be to print the lines above is not worth putting in every
install, including the ones that never run the web app.

Two things this registry is deliberate about
--------------------------------------------
* **Bounded cardinality.**  A ``route`` label comes from the *route template*
  (``/api/chat/{session_id}``), never the raw path, and a metric refuses to grow
  past :data:`MAX_SERIES_PER_METRIC` distinct label sets.  A scraper that dies
  of memory because a path carried an id is a self-inflicted outage; the refused
  label set is counted in ``spotify_metrics_series_dropped_total`` instead of
  being silently ignored.
* **Never breaks the caller.**  Recording a metric is a dict update under a
  lock, so the instrumented paths (a request, a SQL statement, an LLM call) call
  it without a ``try``.

Histogram buckets are stored **cumulatively**, which is how the exposition
format defines them (``_bucket{le="0.1"}`` counts everything at or below 0.1 s),
and the last bucket is always the ``+Inf`` one.  A renderer that has to add them
up at scrape time is a renderer that can disagree with itself.
"""

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

#: Bucket upper bounds, in seconds, shared by every latency histogram.  They
#: span "a cached fragment" to "a slow analytics query" — the range this app
#: actually produces.
LATENCY_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
)

#: Metric kinds, spelled the way the exposition format spells them.
COUNTER = "counter"
HISTOGRAM = "histogram"

#: How many distinct label sets one metric may hold before it drops new ones.
MAX_SERIES_PER_METRIC = 200

#: Content type of the ``/metrics`` response — the format's own media type.
PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

# ── The metric families this application publishes ─────────────────────────
# Declared (not merely created on first use) so ``/metrics`` lists them from the
# first scrape: a dashboard built against an empty registry must not have to
# wait for traffic before its series exist.

HTTP_REQUESTS_TOTAL = "spotify_http_requests_total"
HTTP_REQUEST_DURATION_SECONDS = "spotify_http_request_duration_seconds"
LLM_CALLS_TOTAL = "spotify_llm_calls_total"
LLM_CALL_DURATION_SECONDS = "spotify_llm_call_duration_seconds"
DB_QUERIES_TOTAL = "spotify_db_queries_total"
DB_QUERY_DURATION_SECONDS = "spotify_db_query_duration_seconds"
CHAT_TURNS_TOTAL = "spotify_chat_turns_total"
CHAT_TURN_DURATION_SECONDS = "spotify_chat_turn_duration_seconds"
SERIES_DROPPED_TOTAL = "spotify_metrics_series_dropped_total"

_HELP: dict[str, str] = {
    HTTP_REQUESTS_TOTAL: "HTTP requests handled, by method, route and status.",
    HTTP_REQUEST_DURATION_SECONDS: (
        "HTTP request duration in seconds, by method and route.  For a streamed "
        "response this is time to first byte: the span is recorded when the "
        "response headers are sent, and the body keeps flowing after it."
    ),
    LLM_CALLS_TOTAL: (
        "LLM calls, by rail, provider, intended model and outcome.  The model "
        "label is the one the client set out to use; a failover the call made "
        "for itself is visible on the trace span instead."
    ),
    LLM_CALL_DURATION_SECONDS: "LLM call duration in seconds, by rail and provider.",
    DB_QUERIES_TOTAL: "Database statements executed, by operation and outcome.",
    DB_QUERY_DURATION_SECONDS: (
        "Database statement duration in seconds, by operation (SELECT, WITH, …)."
    ),
    CHAT_TURNS_TOTAL: (
        "Chat turns served, by outcome (ok, error, cancelled, deadline).  "
        "'cancelled' is a client that walked away mid-stream, not a failure."
    ),
    CHAT_TURN_DURATION_SECONDS: "Chat turn duration in seconds, by outcome.",
    SERIES_DROPPED_TOTAL: (
        "Label sets refused because a metric reached its cardinality ceiling.  "
        "Non-zero means a caller is labelling a metric with something unbounded."
    ),
}

LabelSet = tuple[tuple[str, str], ...]


def _label_value(value: Any) -> str:
    """A label value as text.  ``None`` reads as ``unknown``, not as empty."""
    if value is None:
        return "unknown"
    return str(value)


def _labels(labels: Mapping[str, Any] | None) -> LabelSet:
    """Normalise a caller's labels to a sorted, hashable, string-only tuple."""
    if not labels:
        return ()
    return tuple(
        sorted((str(key), _label_value(value)) for key, value in labels.items())
    )


def _escape(value: str) -> str:
    """Escape a label value for the exposition format."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _labels_text(labels: LabelSet, extra: tuple[str, str] | None = None) -> str:
    """Render a label set, optionally with one more pair appended (``le``)."""
    pairs = list(labels)
    if extra is not None:
        pairs.append(extra)
    if not pairs:
        return ""
    rendered = ",".join(f'{key}="{_escape(value)}"' for key, value in pairs)
    return "{" + rendered + "}"


def _number(value: float) -> str:
    """A Prometheus-friendly number: no trailing zeros, no exponent games."""
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.6g}"


@dataclass
class _Histogram:
    """One series of a histogram: cumulative bucket counts, sum and count."""

    buckets: list[float] = field(
        default_factory=lambda: [0.0] * (len(LATENCY_BUCKETS) + 1)
    )
    total: float = 0.0
    count: int = 0

    def observe(self, seconds: float) -> None:
        """Count one observation: every bucket it falls into, cumulatively."""
        for index, bound in enumerate(LATENCY_BUCKETS):
            if seconds <= bound:
                for position in range(index, len(self.buckets)):
                    self.buckets[position] += 1
                break
        else:
            # Past the last bound: only the +Inf bucket, which always exists.
            self.buckets[-1] += 1
        self.total += seconds
        self.count += 1


class MetricsRegistry:
    """Counters and histograms with a Prometheus text renderer.

    Thread-safe: recorded from request handlers, SQLAlchemy's cursor events (a
    worker thread, for the sync engine) and background jobs alike.
    """

    def __init__(self, *, max_series_per_metric: int = MAX_SERIES_PER_METRIC) -> None:
        self._lock = threading.Lock()
        self._kinds: dict[str, str] = {}
        self._help: dict[str, str] = {}
        self._counters: dict[str, dict[LabelSet, float]] = {}
        self._histograms: dict[str, dict[LabelSet, _Histogram]] = {}
        self._max_series = max_series_per_metric

    # ── Declaration ─────────────────────────────────────────────────────

    def declare(self, name: str, kind: str, help_text: str) -> None:
        """Publish a metric family even before it has a value."""
        with self._lock:
            self._declare_locked(name, kind, help_text)

    def _declare_locked(self, name: str, kind: str, help_text: str) -> None:
        self._kinds[name] = kind
        self._help[name] = help_text
        if kind == COUNTER:
            self._counters.setdefault(name, {})
        else:
            self._histograms.setdefault(name, {})

    def _ensure_locked(self, name: str, kind: str) -> None:
        if name not in self._kinds:
            self._declare_locked(name, kind, "")

    # ── Recording ───────────────────────────────────────────────────────

    def increment(
        self,
        name: str,
        labels: Mapping[str, Any] | None = None,
        amount: float = 1.0,
    ) -> None:
        """Add *amount* to a counter series, declaring the metric if needed."""
        key = _labels(labels)
        with self._lock:
            self._ensure_locked(name, COUNTER)
            series = self._counters[name]
            if key not in series:
                if len(series) >= self._max_series:
                    self._drop_locked(name)
                    return
                series[key] = 0.0
            series[key] += amount

    def observe(
        self,
        name: str,
        seconds: float,
        labels: Mapping[str, Any] | None = None,
    ) -> None:
        """Record one observation in a histogram series."""
        key = _labels(labels)
        with self._lock:
            self._ensure_locked(name, HISTOGRAM)
            series = self._histograms[name]
            if key not in series:
                if len(series) >= self._max_series:
                    self._drop_locked(name)
                    return
                series[key] = _Histogram()
            series[key].observe(seconds)

    def _drop_locked(self, name: str) -> None:
        """Count a refused label set against the *metric that refused it*."""
        self._ensure_locked(SERIES_DROPPED_TOTAL, COUNTER)
        series = self._counters[SERIES_DROPPED_TOTAL]
        key = _labels({"metric": name})
        series[key] = series.get(key, 0.0) + 1

    # ── Reading ─────────────────────────────────────────────────────────

    def counter_value(
        self, name: str, labels: Mapping[str, Any] | None = None
    ) -> float:
        """The current value of one counter series (0.0 when never incremented)."""
        with self._lock:
            return self._counters.get(name, {}).get(_labels(labels), 0.0)

    def histogram_count(
        self, name: str, labels: Mapping[str, Any] | None = None
    ) -> int:
        """How many observations one histogram series holds."""
        with self._lock:
            series = self._histograms.get(name, {}).get(_labels(labels))
            return series.count if series is not None else 0

    def histogram_sum(
        self, name: str, labels: Mapping[str, Any] | None = None
    ) -> float:
        """The summed observations of one histogram series, in its own unit."""
        with self._lock:
            series = self._histograms.get(name, {}).get(_labels(labels))
            return series.total if series is not None else 0.0

    def bucket_counts(
        self, name: str, labels: Mapping[str, Any] | None = None
    ) -> list[float]:
        """Cumulative bucket counts, in :data:`LATENCY_BUCKETS` order, plus +Inf."""
        with self._lock:
            series = self._histograms.get(name, {}).get(_labels(labels))
            return list(series.buckets) if series is not None else []

    def snapshot(self) -> dict[str, Any]:
        """A JSON-able view of every series — for tests and for a status page.

        Not part of the scrape format: ``/metrics`` renders the text form; this
        exists so a caller can ask the same numbers as data without parsing it.
        """
        with self._lock:
            counters = {
                name: {_labels_text(key): value for key, value in series.items()}
                for name, series in self._counters.items()
            }
            histograms = {
                name: {
                    _labels_text(key): {
                        "count": entry.count,
                        "sum": entry.total,
                        "buckets": list(
                            zip(LATENCY_BUCKETS, entry.buckets, strict=False)
                        ),
                        "inf": entry.buckets[-1],
                    }
                    for key, entry in series.items()
                }
                for name, series in self._histograms.items()
            }
        return {"counters": counters, "histograms": histograms}

    def render(self) -> str:
        """The whole registry as Prometheus text (always newline-terminated)."""
        with self._lock:
            names = sorted(self._kinds)
            counters = {name: dict(self._counters.get(name, {})) for name in names}
            histograms = {name: dict(self._histograms.get(name, {})) for name in names}
            kinds = dict(self._kinds)
            helps = dict(self._help)

        lines: list[str] = []
        for name in names:
            lines.append(f"# HELP {name} {helps[name]}")
            lines.append(f"# TYPE {name} {kinds[name]}")
            if kinds[name] == COUNTER:
                for key, value in sorted(counters[name].items()):
                    lines.append(f"{name}{_labels_text(key)} {_number(value)}")
                continue
            for key, entry in sorted(histograms[name].items()):
                for index, bound in enumerate(LATENCY_BUCKETS):
                    bucket = _labels_text(key, ("le", _number(bound)))
                    lines.append(
                        f"{name}_bucket{bucket} {_number(entry.buckets[index])}"
                    )
                inf_bucket = _labels_text(key, ("le", "+Inf"))
                lines.append(f"{name}_bucket{inf_bucket} {entry.buckets[-1]}")
                lines.append(f"{name}_sum{_labels_text(key)} {_number(entry.total)}")
                lines.append(f"{name}_count{_labels_text(key)} {entry.count}")
        return "\n".join(lines) + "\n"

    def reset(self) -> None:
        """Drop every series but keep the declarations (test hygiene)."""
        with self._lock:
            for name in self._counters:
                self._counters[name] = {}
            for name in self._histograms:
                self._histograms[name] = {}


def _declare_known_metrics(registry: MetricsRegistry) -> None:
    """Declare every family this application publishes, with its help text."""
    for name, help_text in _HELP.items():
        kind = COUNTER if name.endswith("_total") else HISTOGRAM
        registry.declare(name, kind, help_text)


#: The process-wide registry every instrumented call site records into.
global_metrics = MetricsRegistry()
_declare_known_metrics(global_metrics)


__all__ = [
    "CHAT_TURNS_TOTAL",
    "CHAT_TURN_DURATION_SECONDS",
    "COUNTER",
    "DB_QUERIES_TOTAL",
    "DB_QUERY_DURATION_SECONDS",
    "HISTOGRAM",
    "HTTP_REQUEST_DURATION_SECONDS",
    "HTTP_REQUESTS_TOTAL",
    "LATENCY_BUCKETS",
    "LLM_CALL_DURATION_SECONDS",
    "LLM_CALLS_TOTAL",
    "MAX_SERIES_PER_METRIC",
    "MetricsRegistry",
    "PROMETHEUS_CONTENT_TYPE",
    "SERIES_DROPPED_TOTAL",
    "global_metrics",
]
