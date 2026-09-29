"""Structured logs, one line per event, every line carrying the correlation id.

Roadmap I-13 asks for *"structured logs with correlation ids"*.  This module is
both halves:

* **the id**, on every record — the ``CorrelationIdFilter`` roadmap I-5 already
  ships is attached to each handler, so ``%(correlation_id)s`` works in any
  format string, and the JSON formatter writes it as a field;
* **the structure**, switched on with ``LOG_FORMAT=json``: one JSON object per
  line (``ts``, ``level``, ``logger``, ``event``, ``correlation_id``, plus
  whatever named fields the call site attached).  That is what Cloud Logging
  indexes and what ``jq`` reads, and it is why the request line the middleware
  emits carries ``method``, ``route``, ``status`` and ``duration_ms`` as fields
  rather than as a sentence somebody has to parse with a regex.

The default is unchanged
------------------------
``LOG_FORMAT`` defaults to ``text``: an existing handler's formatter is left
exactly as it is (uvicorn's colours included), and only a handler with **no**
formatter gets the plain-text format that carries the id.  Nothing in this
module turns logging into JSON behind an operator's back; ``LOG_FORMAT=json``
is a deliberate deployment choice, and ``LOG_LEVEL`` names the root level.

Three things this module *does* change, all deliberately
---------------------------------------------------------
* It attaches a handler to the root logger **only when there is none**, so an
  app served by uvicorn (which configures its own ``uvicorn.*`` loggers and
  leaves root bare) still writes its own lines somewhere.
* It raises the root level from Python's library default (``WARNING``) to
  ``INFO``, because every event this item exists to emit is INFO: at WARNING the
  request line and the chat-turn line would be dropped before any handler saw
  them.  A level named by ``LOG_LEVEL``, or passed by the caller, wins.
* In JSON mode it replaces the formatters of the root handlers it can see.
  ``uvicorn``'s access log keeps its own format (its logger does not propagate);
  that is the one log line this module does not restructure.

Secrets are not a log's business
--------------------------------
Messages are written as the call site wrote them.  The one exception this
repository needs — a DSN or a ``password=`` pair reaching a *response* — is
handled where responses are built (``api/errors.redact_secrets``); this module
adds no second redactor that could disagree with it.
"""

import json
import logging
import os
from typing import Any

from spotify_ai.observability.correlation import (
    NO_CORRELATION_ID,
    current_correlation_id,
    install_correlation_logging,
)

#: ``LOG_FORMAT=json`` selects the JSON formatter; anything else is text.
LOG_FORMAT_ENV = "LOG_FORMAT"
#: ``LOG_LEVEL=INFO`` (or DEBUG, WARNING…) sets the root logger's level.
LOG_LEVEL_ENV = "LOG_LEVEL"

TEXT_MODE = "text"
JSON_MODE = "json"

#: The plain-text format used when a handler has none.  It carries the id so a
#: text-format deployment can still grep one request out of a log.
TEXT_FORMAT = "%(asctime)s %(levelname)-8s %(name)s [%(correlation_id)s] %(message)s"

#: Marks a handler this module created, so repeated calls cannot stack handlers.
HANDLER_MARKER = "_spotify_observability_handler"

#: The name of the ``extra=`` dict a call site uses for structured fields.
FIELDS_EXTRA = "obs"


def _jsonable(value: Any) -> Any:
    """Anything a call site passes becomes something ``json`` can write."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    return str(value)


class JsonLogFormatter(logging.Formatter):
    """One JSON object per record, correlation id first-class."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
            "correlation_id": (
                getattr(record, "correlation_id", None) or current_correlation_id()
            ),
            "module": record.module,
            "line": record.lineno,
        }
        fields = getattr(record, FIELDS_EXTRA, None)
        if isinstance(fields, dict):
            for key, value in fields.items():
                payload[str(key)] = _jsonable(value)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def log_event(logger: logging.Logger, level: int, event: str, **fields: Any) -> None:
    """One line: *event* plus named fields, on the record and in the JSON.

    The correlation id is stamped on the record rather than only formatted from
    the context variable, so a line emitted while a handler's context is winding
    down still names the request it belongs to — which is exactly the case for
    the request line, emitted after the correlation middleware has reset the
    context.  A caller that knows the id (``correlation_id=…``) gets to say it;
    otherwise the id in flight is used.
    """
    named = fields.pop("correlation_id", None) or current_correlation_id()
    logger.log(
        level,
        event,
        extra={
            "correlation_id": named,
            FIELDS_EXTRA: fields,
        },
    )


def structured_logging_enabled() -> bool:
    """Whether this process is configured for JSON lines (``LOG_FORMAT=json``)."""
    return os.getenv(LOG_FORMAT_ENV, TEXT_MODE).strip().lower() == JSON_MODE


def _level_from_env() -> int | None:
    raw = os.getenv(LOG_LEVEL_ENV, "").strip().upper()
    if not raw:
        return None
    return logging.getLevelNamesMapping().get(raw)


def configure_structured_logging(
    *,
    mode: str | None = None,
    level: int | None = None,
) -> logging.Formatter:
    """Make the root logger structured-or-not, idempotently.

    Called once by ``create_app`` and harmless to call again (tests build the
    app dozens of times per run): a handler with no formatter gets one, every
    handler gets the correlation filter, and existing formatters are replaced
    only in JSON mode — which is the mode that asks for exactly that.

    Returns the formatter that is now in effect, so a caller can assert what it
    asked for.
    """
    selected = (mode or os.getenv(LOG_FORMAT_ENV, TEXT_MODE)).strip().lower()
    root = logging.getLogger()
    if level is not None:
        root.setLevel(level)
    elif (env_level := _level_from_env()) is not None:
        root.setLevel(env_level)
    elif root.level in (logging.NOTSET, logging.WARNING):
        # Python's library default is WARNING, and the app's own loggers inherit
        # it: every INFO event this module exists to emit — the request line, the
        # chat-turn line — would be dropped before any handler saw it.  A level
        # set deliberately (LOG_LEVEL, or by the caller) is left alone.
        root.setLevel(logging.INFO)

    if not root.handlers:
        handler = logging.StreamHandler()
        setattr(handler, HANDLER_MARKER, True)
        root.addHandler(handler)

    formatter: logging.Formatter
    if selected == JSON_MODE:
        formatter = JsonLogFormatter()
        for handler in root.handlers:
            handler.setFormatter(formatter)
    else:
        formatter = logging.Formatter(TEXT_FORMAT)
        for handler in root.handlers:
            if handler.formatter is None:
                handler.setFormatter(formatter)

    # The filter is what makes %(correlation_id)s format at all.  It is additive
    # and already idempotent, so attaching it here is the whole story.
    install_correlation_logging(root)
    return root.handlers[-1].formatter or formatter


__all__ = [
    "FIELDS_EXTRA",
    "HANDLER_MARKER",
    "JSON_MODE",
    "LOG_FORMAT_ENV",
    "LOG_LEVEL_ENV",
    "JsonLogFormatter",
    "NO_CORRELATION_ID",
    "TEXT_FORMAT",
    "TEXT_MODE",
    "configure_structured_logging",
    "log_event",
    "structured_logging_enabled",
]
