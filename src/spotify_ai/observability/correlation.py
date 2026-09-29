"""One correlation id per request, readable from anywhere in the process.

Roadmap I-5 (`api/errors.py`) already owns the id: ``CorrelationIdMiddleware``
mints or honours it, the exception handlers stamp it and write it next to a
traceback, and the response carries it as ``X-Correlation-ID``.  This module is
the **read-only view** of that same id for the layers that are not the web layer
— the database instrumentation and the LLM client — plus the redactor the error
layer publishes, so instrumentation never has to import FastAPI to ask *"which
request am I in?"*.

Nothing here mints an id.  If a background job (the learning scheduler, a CLI
run) reaches instrumentation with no request in flight, the id is ``None`` and
:func:`current_correlation_id` returns the placeholder ``"-"`` rather than
inventing one that no log line and no response will ever carry.
"""

from spotify_ai.api.errors import (
    CORRELATION_ID_HEADER,
    CorrelationIdFilter,
    CorrelationIdFormatter,
    correlation_id_var,
    ensure_correlation_id,
    get_correlation_id,
    install_correlation_logging,
    new_correlation_id,
)

#: What a span or a log line says when there is no request in flight.
NO_CORRELATION_ID = "-"

__all__ = [
    "CORRELATION_ID_HEADER",
    "CorrelationIdFilter",
    "CorrelationIdFormatter",
    "NO_CORRELATION_ID",
    "correlation_id_var",
    "current_correlation_id",
    "ensure_correlation_id",
    "get_correlation_id",
    "install_correlation_logging",
    "new_correlation_id",
]


def current_correlation_id() -> str:
    """The id for the current context, or ``"-"`` outside a request.

    A single reading point for instrumentation, so a span recorded during a
    background job cannot look like a span recorded during a request that never
    existed.
    """
    return get_correlation_id() or NO_CORRELATION_ID
