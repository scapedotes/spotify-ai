"""One correlation id, every stage: web → query → LLM (roadmap I-13).

What a span is here
-------------------
A span is *"this named thing took this long, inside this request, and here is
what it touched"*.  It is not an OpenTelemetry span and this is not a tracing
backend: the recorder holds the last few hundred spans **in the process** so
``GET /api/system/trace/{correlation_id}`` can answer the question an alert
(roadmap A-9) leaves behind — *what did the request that tripped this actually
do?*  That answer has to exist locally, without a collector, because the app
runs in one container and the person asking is the owner.

Every span carries the correlation id of the request it belongs to, taken from
the id roadmap I-5 mints (``api/errors.py``) — never a new one.  Nesting is a
context variable: opening a span inside another makes the inner one its child,
so ``http.request → chat.turn → llm.invoke`` is a chain rather than three
unrelated lines.  A span opened outside a request (a background job, a CLI run)
carries the placeholder ``"-"`` and is still recorded.

Honest limits, stated rather than hidden
----------------------------------------
* **In-process and bounded.**  Spans are lost on restart, and the oldest are
  dropped beyond :data:`DEFAULT_MAX_SPANS`.  That is the trade for having no
  collector; a real backend replaces :class:`SpanRecorder` and this interface
  stays.
* **Streaming ends at the headers.**  The ``http.request`` span a SSE response
  produces covers time to first byte, not the length of the stream — the body is
  produced after the middleware has returned.  The ``chat.turn`` span covers the
  turn itself, which is the number that matters.
* **Best effort.**  Recording never raises into the instrumented path: a bug in
  observability must not become a bug in the request.
"""

import asyncio
import logging
import threading
import time
import uuid
from collections import deque
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from spotify_ai.observability.correlation import (
    correlation_id_var,
    current_correlation_id,
)

logger = logging.getLogger(__name__)

#: How many spans the process keeps.  A request produces ~5; this is the last
#: ~100 requests, which is what a person diagnosing an alert actually looks at.
DEFAULT_MAX_SPANS = 500

#: Span name → the stage of a request it belongs to.  The stages are the ones
#: the roadmap's acceptance criterion names: web → query → LLM.
STAGES: dict[str, str] = {
    "http.request": "web",
    "chat.turn": "chat",
    "db.query": "query",
    "llm.invoke": "llm",
    "llm.stream": "llm",
}

#: The order stages are reported in, so a trace reads like the request flowed.
STAGE_ORDER: tuple[str, ...] = ("web", "chat", "query", "llm")

#: The stage name for a span this module does not know about.
OTHER_STAGE = "other"

#: Span statuses.  ``cancelled`` is not a failure: the client went away, which
#: is exactly what a streamed chat turn is allowed to do (roadmap I-12).  A
#: ``deadline`` is: the turn ended because its own budget ran out, and the
#: status exists so that is not recorded as a clean run.
STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUS_CANCELLED = "cancelled"
STATUS_DEADLINE = "deadline"

#: What a span is called when nobody recorded a name for it.
UNKNOWN = "unknown"


@dataclass(frozen=True)
class Span:
    """One recorded span, as returned by a trace lookup."""

    name: str
    correlation_id: str
    span_id: str
    parent_id: str | None
    started_at: float
    duration_ms: float
    status: str = STATUS_OK
    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def stage(self) -> str:
        """Which stage of the request this span belongs to."""
        return STAGES.get(self.name, OTHER_STAGE)

    def to_dict(self) -> dict[str, Any]:
        """A JSON-able span, with the timestamp as an ISO-8601 UTC string."""
        return {
            "name": self.name,
            "stage": self.stage,
            "correlation_id": self.correlation_id,
            "span_id": self.span_id,
            "parent_id": self.parent_id,
            "started_at": datetime.fromtimestamp(self.started_at, UTC).isoformat(),
            "duration_ms": round(self.duration_ms, 3),
            "status": self.status,
            "attributes": dict(self.attributes),
        }


@dataclass
class SpanHandle:
    """The mutable handle a ``with span(...)`` block gets.

    Attributes set after the span opens (``intent``, the model that actually
    answered, the number of response characters) land on the recorded span,
    because the span is built when the block exits rather than when it opens.
    :meth:`set_status` is for the case a call site *catches* the failure itself
    and therefore has to say so — a block that lets an exception out is marked
    by the span, but a block that swallows one has to mark itself.

    ``correlation_id`` is mutable for the same reason: the request span opens
    *before* the correlation layer has minted the id it will stamp on the
    response, so the middleware sets it when the response start goes past and
    the span is recorded under the id the caller actually saw.
    """

    span_id: str
    name: str
    correlation_id: str
    attributes: dict[str, Any] = field(default_factory=dict)
    status: str = STATUS_OK

    def set_attribute(self, key: str, value: Any) -> None:
        """Attach a fact learned during the span."""
        self.attributes[key] = value

    def set_status(self, status: str) -> None:
        """Say how the span ended, when the exception did not say it for you."""
        self.status = status


#: The span currently being produced in this context — the parent of the next.
current_span_var: ContextVar[str | None] = ContextVar(
    "observability_current_span", default=None
)


def new_span_id() -> str:
    """A short, opaque span id.  Only unique within the process is enough."""
    return uuid.uuid4().hex[:16]


def record_span(
    name: str,
    *,
    correlation_id: str | None = None,
    duration_ms: float,
    status: str = STATUS_OK,
    span_id: str | None = None,
    parent_id: str | None = None,
    started_at: float | None = None,
    attributes: Mapping[str, Any] | None = None,
) -> Span:
    """Build and record one span, returning it.

    The single entry point for both the context manager below and the request
    middleware, which times a response it never wraps in a ``with`` block.
    """
    span_value = Span(
        name=name,
        correlation_id=correlation_id or current_correlation_id(),
        span_id=span_id or new_span_id(),
        parent_id=parent_id if parent_id is not None else current_span_var.get(),
        started_at=started_at if started_at is not None else time.time(),
        duration_ms=duration_ms,
        status=status,
        attributes=dict(attributes or {}),
    )
    global_traces.record(span_value)
    return span_value


@contextmanager
def span(
    name: str,
    *,
    correlation_id: str | None = None,
    parent_id: str | None = None,
    **attributes: Any,
) -> Iterator[SpanHandle]:
    """Time a block as a named span, nested under the span around it.

    ``correlation_id=`` binds the id explicitly — what a streamed handler does,
    because a generator's context is a copy and the id it was called with is
    the honest one to stamp.  Without it the id in flight is used.

    The span is recorded on every exit path: normal return, an exception
    (``status="error"``, re-raised unchanged) and a generator being closed under
    the caller (``status="cancelled"`` — a client that walked away).
    """
    cid = correlation_id or current_correlation_id()
    cid_token = correlation_id_var.set(cid) if correlation_id else None
    handle = SpanHandle(
        span_id=new_span_id(),
        name=name,
        correlation_id=cid,
        attributes=dict(attributes),
    )
    parent = parent_id if parent_id is not None else current_span_var.get()
    span_token = current_span_var.set(handle.span_id)
    started_at = time.time()
    started = time.perf_counter()
    status = STATUS_OK
    try:
        yield handle
    except GeneratorExit, asyncio.CancelledError:
        # The caller walked away, or the platform cancelled the task: neither is
        # a failure of the work, and recording both as "error" is what makes an
        # alert noisy about a client that closed a tab.
        status = STATUS_CANCELLED
        raise
    except BaseException:
        status = STATUS_ERROR
        raise
    finally:
        # Reset the context *before* recording.  ``record_span`` inherits the
        # span in flight when it is not handed a parent, and this span is no
        # longer in flight — without the reset a top-level span would resolve
        # its parent to itself, which is exactly the bug this ordering exists
        # to prevent.  A nested span passes its captured parent explicitly, so
        # nothing about the chain depends on the reset happening after.
        current_span_var.reset(span_token)
        if cid_token is not None:
            correlation_id_var.reset(cid_token)
        try:
            record_span(
                name,
                # Read from the handle at close, so a span that learns its id
                # later (the request span does) records under the right one.
                correlation_id=handle.correlation_id,
                duration_ms=(time.perf_counter() - started) * 1000,
                status=status if status != STATUS_OK else handle.status,
                span_id=handle.span_id,
                parent_id=parent,
                started_at=started_at,
                attributes=handle.attributes,
            )
        except Exception:  # pragma: no cover - recording must never break a caller
            logger.debug("could not record a span", exc_info=True)


class SpanRecorder:
    """A bounded, thread-safe ring of recent spans, indexed by correlation id."""

    def __init__(self, *, max_spans: int = DEFAULT_MAX_SPANS) -> None:
        self._lock = threading.Lock()
        self._spans: deque[Span] = deque(maxlen=max_spans)

    def record(self, span_value: Span) -> None:
        """Keep one span, dropping the oldest if the ring is full."""
        with self._lock:
            self._spans.append(span_value)

    def clear(self) -> None:
        """Forget every span (test hygiene)."""
        with self._lock:
            self._spans.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._spans)

    def spans_for(self, correlation_id: str) -> list[Span]:
        """Every recorded span for one id, oldest first."""
        with self._lock:
            found = [
                item for item in self._spans if item.correlation_id == correlation_id
            ]
        return sorted(found, key=lambda item: item.started_at)

    def recent(self, limit: int = 20) -> list[Span]:
        """The newest spans, oldest first."""
        with self._lock:
            found = list(self._spans)[-limit:]
        return found

    def recent_correlation_ids(self, limit: int = 20) -> list[str]:
        """The ids of the most recently seen requests, newest first.

        The span carried by the ``http.request`` name is the request itself; only
        those start a trace, so only those name one.
        """
        seen: list[str] = []
        for item in reversed(self.recent(limit=limit * 8)):
            if item.name != "http.request" or item.correlation_id in seen:
                continue
            seen.append(item.correlation_id)
            if len(seen) >= limit:
                break
        return seen

    def trace(self, correlation_id: str) -> dict[str, Any] | None:
        """Everything known about one request, or ``None`` when nothing is.

        ``stages`` is the acceptance criterion made legible: what the *web*
        layer did, what the *chat* turn did, which *query* ran, which *llm*
        call answered — all under the one id.
        """
        spans = self.spans_for(correlation_id)
        if not spans:
            return None
        stages: dict[str, list[dict[str, Any]]] = {name: [] for name in STAGE_ORDER}
        for item in spans:
            stages.setdefault(item.stage, []).append(item.to_dict())
        request = next((item for item in spans if item.name == "http.request"), None)
        return {
            "correlation_id": correlation_id,
            "found": True,
            "complete": request is not None,
            "span_count": len(spans),
            "duration_ms": round(
                sum(item.duration_ms for item in spans)
                if request is None
                else request.duration_ms,
                3,
            ),
            "stages": {name: value for name, value in stages.items() if value},
            "spans": [item.to_dict() for item in spans],
        }


#: The process-wide span ring every instrumented call site records into.
global_traces = SpanRecorder()


__all__ = [
    "DEFAULT_MAX_SPANS",
    "OTHER_STAGE",
    "STAGE_ORDER",
    "STAGES",
    "STATUS_CANCELLED",
    "STATUS_DEADLINE",
    "STATUS_ERROR",
    "STATUS_OK",
    "Span",
    "SpanHandle",
    "SpanRecorder",
    "current_span_var",
    "global_traces",
    "new_span_id",
    "record_span",
    "span",
]
