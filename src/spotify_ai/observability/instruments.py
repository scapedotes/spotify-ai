"""The three places a chat turn reaches outside itself (roadmap I-13).

Instrumenting the *call sites* rather than every handler is the point: a handler
added tomorrow is traced, counted and timed without knowing this module exists.

1. **Every SQL statement**, through SQLAlchemy's own cursor events
   (:func:`instrument_engine`).  One listener on the engine covers the ORM, the
   raw ``text()`` queries the analytics service runs and the SQL the NL→SQL
   engine generates — the query stage of every request, not just the chat ones.
   It also feeds roadmap I-12's existing ``global_telemetry`` DB figures, so the
   ``/api/system/status`` page stops relying on whoever remembered to call it.
2. **Every LLM call** (:func:`llm_span`) — one span named ``llm.invoke`` or
   ``llm.stream`` plus a counter and a histogram, recorded around the client's
   own method, so a rail that starts failing is visible as a rising error rate
   and a changing latency before anybody reads a trace.
3. **Every chat turn** (:func:`chat_turn_span`) — the span that ties web → query
   → LLM together for one correlation id.

Honest limits
-------------
* Labels are low-cardinality on purpose (rail, provider, intended model,
  operation, outcome).  A model that a *failover* switched to is an attribute on
  the span, not a label on a counter: one broken rail must not mint a series.
* The database event listeners are attached to the module-level engines when
  ``db/session.py`` is imported, and they are idempotent, so importing the app
  twice cannot double-count a statement.
* Nothing here raises into the instrumented path.  A metric that breaks a query
  is worse than the metric it was trying to record.
"""

import asyncio
import logging
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import event

from spotify_ai.analytics.telemetry import global_telemetry
from spotify_ai.observability.logging import log_event
from spotify_ai.observability.metrics import (
    CHAT_TURN_DURATION_SECONDS,
    CHAT_TURNS_TOTAL,
    DB_QUERIES_TOTAL,
    DB_QUERY_DURATION_SECONDS,
    LLM_CALL_DURATION_SECONDS,
    LLM_CALLS_TOTAL,
    global_metrics,
)
from spotify_ai.observability.tracing import (
    STATUS_OK,
    SpanHandle,
    record_span,
    span,
)

logger = logging.getLogger("spotify_ai.observability.instruments")

#: Where a connection keeps the start times of its in-flight statements.
#: SQLAlchemy's own recipe: ``conn.info`` is per connection, and one connection
#: runs one statement at a time, so a list is a stack and a stack is correct.
_START_TIMES_KEY = "spotify_observability_query_starts"

#: Longest statement text a span keeps.  Enough to recognise the query, short
#: enough that a trace listing stays readable.
STATEMENT_LIMIT = 120

#: Statement keywords worth their own series; everything else is ``OTHER``.
_SQL_OPERATION_RE = re.compile(r"[A-Za-z]+")

#: Values a label falls back to when a client cannot say.
UNKNOWN = "unknown"


def _operation(statement: Any) -> str:
    """The leading SQL keyword (``SELECT``, ``WITH``, ``INSERT``, …)."""
    if not isinstance(statement, str):
        return "OTHER"
    match = _SQL_OPERATION_RE.search(statement)
    if match is None:
        return "OTHER"
    return match.group(0).upper()[:16]


def _summarise(statement: Any) -> str:
    """One line of SQL, whitespace collapsed and clipped, for a span."""
    if not isinstance(statement, str):
        return ""
    collapsed = " ".join(statement.split())
    if len(collapsed) <= STATEMENT_LIMIT:
        return collapsed
    return collapsed[: STATEMENT_LIMIT - 1] + "…"


# =====================================================================
# 1. The database
# =====================================================================


def _before_cursor_execute(
    conn: Any,
    cursor: Any,
    statement: Any,
    parameters: Any,
    context: Any,
    executemany: bool,
) -> None:
    """SQLAlchemy event: remember when this connection started a statement."""
    try:
        conn.info.setdefault(_START_TIMES_KEY, []).append(time.perf_counter())
    except Exception:  # pragma: no cover - instrumentation must never raise
        logger.debug("could not start timing a statement", exc_info=True)


def _after_cursor_execute(
    conn: Any,
    cursor: Any,
    statement: Any,
    parameters: Any,
    context: Any,
    executemany: bool,
) -> None:
    """SQLAlchemy event: record a statement that answered."""
    try:
        stack = conn.info.get(_START_TIMES_KEY) or []
        started = stack.pop() if stack else None
        if started is None:
            return
        seconds = time.perf_counter() - started
        operation = _operation(statement)
        global_metrics.increment(
            DB_QUERIES_TOTAL, labels={"operation": operation, "outcome": "ok"}
        )
        global_metrics.observe(
            DB_QUERY_DURATION_SECONDS, seconds, labels={"operation": operation}
        )
        record_span(
            "db.query",
            duration_ms=seconds * 1000,
            attributes={"operation": operation, "statement": _summarise(statement)},
        )
        global_telemetry.record_db_query(seconds * 1000)
    except Exception:  # pragma: no cover - instrumentation must never raise
        logger.debug("could not record a statement", exc_info=True)


def _handle_error(exception_context: Any) -> None:
    """SQLAlchemy event: a statement that failed — pop its start time, count it."""
    try:
        connection = getattr(exception_context, "connection", None)
        if connection is not None:
            stack = connection.info.get(_START_TIMES_KEY)
            if stack:
                stack.pop()
        operation = _operation(getattr(exception_context, "statement", None))
        global_metrics.increment(
            DB_QUERIES_TOTAL, labels={"operation": operation, "outcome": "error"}
        )
    except Exception:  # pragma: no cover - instrumentation must never raise
        logger.debug("could not record a failed statement", exc_info=True)


def instrument_engine(engine: Any) -> bool:
    """Time and count every statement *engine* runs.  Idempotent.

    Accepts either an async engine (whose ``sync_engine`` the listeners belong
    to) or a sync one.  Returns whether this call is what attached them, so a
    caller can assert it happened exactly once.
    """
    sync_engine = getattr(engine, "sync_engine", engine)
    if event.contains(sync_engine, "before_cursor_execute", _before_cursor_execute):
        return False
    event.listen(sync_engine, "before_cursor_execute", _before_cursor_execute)
    event.listen(sync_engine, "after_cursor_execute", _after_cursor_execute)
    event.listen(sync_engine, "handle_error", _handle_error)
    return True


# =====================================================================
# 2. The LLM
# =====================================================================


def client_labels(client: Any) -> tuple[str, str, str]:
    """``(rail, provider, intended model)`` for an LLM client — never raising.

    A client whose rail configuration is broken still records a call: the whole
    point of the metric is to show that the call happened and failed.
    """
    rail = str(getattr(client, "rail", "") or UNKNOWN)
    try:
        provider = str(getattr(client, "_rail_provider", "") or UNKNOWN)
    except Exception:  # a rail without a usable configuration still counts
        provider = UNKNOWN
    model = UNKNOWN
    info = getattr(client, "_provider_info", None)
    if callable(info):
        try:
            details = info()
            if isinstance(details, dict):
                model = str(details.get("model") or UNKNOWN)
        except Exception:
            model = UNKNOWN
    return rail, provider, model


@contextmanager
def llm_span(client: Any, *, operation: str = "invoke") -> Iterator[SpanHandle]:
    """Span, counter and histogram for one LLM call on *client*.

    The span carries the rail, the provider and the intended model; the labels
    are the same, plus the outcome — ``ok``, ``error`` or ``cancelled`` when the
    caller stopped consuming a stream.
    """
    rail, provider, model = client_labels(client)
    outcome = "ok"
    started = time.perf_counter()
    with span(
        f"llm.{operation}",
        rail=rail,
        provider=provider,
        model=model,
        operation=operation,
    ) as handle:
        try:
            yield handle
        except GeneratorExit, asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except BaseException:
            outcome = "error"
            raise
        finally:
            _record_llm(rail, provider, model, outcome, time.perf_counter() - started)


def _record_llm(
    rail: str, provider: str, model: str, outcome: str, seconds: float
) -> None:
    """The counter and histogram behind :func:`llm_span`.  Never raises."""
    try:
        global_metrics.increment(
            LLM_CALLS_TOTAL,
            labels={
                "rail": rail,
                "provider": provider,
                "model": model or UNKNOWN,
                "outcome": outcome,
            },
        )
        global_metrics.observe(
            LLM_CALL_DURATION_SECONDS,
            seconds,
            labels={"rail": rail, "provider": provider, "model": model or UNKNOWN},
        )
    except Exception:  # pragma: no cover - instrumentation must never raise
        logger.debug("could not record an LLM call", exc_info=True)


# =====================================================================
# 3. The chat turn
# =====================================================================


@contextmanager
def chat_turn_span(
    *, correlation_id: str, session_id: str, question: str
) -> Iterator[SpanHandle]:
    """The whole chat turn, under the caller's correlation id.

    The id is passed in rather than read from the context because a streamed
    handler's generator runs in a copied context: binding the id the request
    arrived with is what makes the web span and the turn span the *same* trace.
    Call sites attach what they learn — ``turn.set_attribute("intent", …)``.

    The turn is counted and logged on every exit path, including the client
    walking away mid-stream (``outcome="cancelled"``, roadmap I-12's abort).
    """
    outcome = "ok"
    started = time.perf_counter()
    with span(
        "chat.turn",
        correlation_id=correlation_id,
        session_id=session_id or UNKNOWN,
        question_chars=len(question or ""),
    ) as handle:
        try:
            yield handle
        except GeneratorExit, asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except BaseException:
            outcome = "error"
            raise
        finally:
            # A call site that caught its own failure (the chat route does) can
            # only report it through the handle's status; that is the honest
            # outcome to label the turn with.
            final = handle.status if handle.status != STATUS_OK else outcome
            _record_chat_turn(
                outcome=final,
                correlation_id=correlation_id,
                session_id=session_id,
                elapsed=time.perf_counter() - started,
                attributes=handle.attributes,
            )


def _record_chat_turn(
    *,
    outcome: str,
    correlation_id: str,
    session_id: str,
    elapsed: float,
    attributes: dict[str, Any],
) -> None:
    """The counter, the histogram and the log line behind a chat turn."""
    try:
        global_metrics.increment(CHAT_TURNS_TOTAL, labels={"outcome": outcome})
        global_metrics.observe(
            CHAT_TURN_DURATION_SECONDS, elapsed, labels={"outcome": outcome}
        )
        log_event(
            logger,
            logging.INFO,
            "chat.turn",
            session_id=session_id or UNKNOWN,
            outcome=outcome,
            intent=attributes.get("intent", UNKNOWN),
            duration_ms=round(elapsed * 1000, 1),
            correlation_id=correlation_id,
        )
    except Exception:  # pragma: no cover - instrumentation must never raise
        logger.debug("could not record a chat turn", exc_info=True)


__all__ = [
    "STATEMENT_LIMIT",
    "UNKNOWN",
    "chat_turn_span",
    "client_labels",
    "instrument_engine",
    "llm_span",
]
