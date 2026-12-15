"""One place where an error becomes an answer (roadmap I-5).

The problem this solves
-----------------------
Before this module, a request that failed produced whatever the SDK, the ORM or
the framework happened to raise.  Three surfaces lied at once: the client saw a
raw message (the roadmap's *"boto3 is not installed"* answer), the log carried
no way to connect the two, and a connection string could appear in a response
body if a driver put one there.

This module draws the line.  Every unhandled failure passes through exactly one
of three typed answers:

* a :class:`~spotify_ai.config.validation.ConfigError` — a fault we detected
  ourselves, answered with the offending environment variable named;
* a pydantic / request-validation failure — a ``422`` naming the field, with the
  rejected value never echoed;
* anything else — a ``500`` carrying nothing but a correlation id.

Every one of them carries a **correlation id** that is echoed to the client (in
the JSON body and on the ``X-Correlation-ID`` response header) and written to
the log line next to the traceback, so a user-visible failure can be tied to a
log entry.

Nothing an attacker or an operator should not see leaves here.  DSNs, secret
``key=value`` pairs and tracebacks are redacted (:func:`redact_secrets`), so a
raw ``postgresql://user:pass@host/db`` can never be the body of a response.

How the pieces fit
------------------
* :data:`correlation_id_var` is the context variable.  :class:`CorrelationIdMiddleware`
  sets it per request (honouring an inbound ``X-Request-ID``/``X-Correlation-ID``)
  and the exception handlers set it too, so it is present whether or not the
  app was mounted behind the middleware.
* :class:`CorrelationIdFilter` / :class:`CorrelationIdFormatter` let a log
  format string read it as ``%(correlation_id)s``.  ``install_correlation_logging``
  attaches the filter to the live handlers; ``create_app`` calls it.
* :func:`register_error_handlers` wires the three handlers onto a
  :class:`~fastapi.FastAPI` instance.  It is the only wiring ``api.main`` needs.
"""

import logging
import re
import uuid
from contextvars import ContextVar
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import HTMLResponse, JSONResponse, Response

from spotify_ai.config.validation import ConfigError

log = logging.getLogger(__name__)

#: Response header carrying the correlation id, set on every response.
CORRELATION_ID_HEADER = "X-Correlation-ID"

#: Inbound headers a caller may use to propose an id (checked in this order).
INBOUND_ID_HEADERS = ("x-correlation-id", "x-request-id")

#: Status for a configuration fault that reached a request.
CONFIG_ERROR_STATUS = 500
#: Status for a request that failed validation.
VALIDATION_ERROR_STATUS = 422
#: Status for anything we did not anticipate.
INTERNAL_ERROR_STATUS = 500

#: The context variable the handlers set and the formatter reads.  ``None``
#: outside a request (a CLI run, a background job) — never an empty string.
correlation_id_var: ContextVar[str | None] = ContextVar("correlation_id", default=None)


# =====================================================================
# Correlation id
# =====================================================================


def new_correlation_id() -> str:
    """A fresh, opaque correlation id."""
    return uuid.uuid4().hex


def get_correlation_id() -> str | None:
    """The id for the current context, or ``None`` outside a request."""
    return correlation_id_var.get()


def ensure_correlation_id() -> str:
    """Return the current id, creating and setting one if there is none."""
    cid = correlation_id_var.get()
    if not cid:
        cid = new_correlation_id()
        correlation_id_var.set(cid)
    return cid


class CorrelationIdFilter(logging.Filter):
    """Add ``record.correlation_id`` so ``%(correlation_id)s`` formats.

    A filter rather than a formatter, because filters are additive: attaching
    one changes no existing log format while making the id available to any
    format string that wants it.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "correlation_id", None):
            record.correlation_id = correlation_id_var.get() or "-"
        return True


class CorrelationIdFormatter(logging.Formatter):
    """A formatter that reads the correlation id straight from the contextvar."""

    def format(self, record: logging.LogRecord) -> str:
        if not getattr(record, "correlation_id", None):
            record.correlation_id = correlation_id_var.get() or "-"
        return super().format(record)


def install_correlation_logging(logger: logging.Logger | None = None) -> None:
    """Attach :class:`CorrelationIdFilter` to the handlers of *logger*.

    Idempotent: a handler that already carries the filter is left alone.  With
    no handlers (the usual case for a bare library import) this is a no-op.
    """
    target = logger if logger is not None else logging.getLogger()
    for handler in target.handlers:
        if not any(isinstance(f, CorrelationIdFilter) for f in handler.filters):
            handler.addFilter(CorrelationIdFilter())


# =====================================================================
# Redaction: nothing a DSN, a secret or a traceback lives through this
# =====================================================================

#: Schemes whose whole URL is a connection string and must never be echoed.
_SECRET_SCHEMES = frozenset(
    {
        "postgres",
        "postgresql",
        "psycopg",
        "psycopg2",
        "mysql",
        "mariadb",
        "sqlite",
        "mongodb",
        "redis",
        "rediss",
        "amqp",
        "mssql",
        "oracle",
    }
)

_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s'\"]+")
_SECRET_KV_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|dsn|database_url|"
    r"connection[_-]?string)\b\s*[=:]\s*(\S+)"
)
_TRACEBACK_MARKER = "Traceback (most recent call last)"

#: Text used whenever a message carried a traceback or nothing is safe to show.
GENERIC_MESSAGE = "an internal error occurred"


def _redact_url(match: re.Match[str]) -> str:
    url = match.group(0)
    scheme = url.split("://", 1)[0].lower()
    # A connection string (any driver) or any URL carrying userinfo is opaque.
    if scheme in _SECRET_SCHEMES or "@" in url:
        return "<redacted>"
    return url


def redact_secrets(text: str) -> str:
    """Return *text* with DSNs, secret pairs and tracebacks removed.

    Conservative by design: a message that cannot be shown safely is replaced
    wholesale rather than partially masked, so no fragment of a credential or a
    stack frame survives.
    """
    if not text:
        return text
    if _TRACEBACK_MARKER in text or any(
        line.lstrip().startswith('File "') for line in text.splitlines()
    ):
        return GENERIC_MESSAGE
    redacted = _URL_RE.sub(_redact_url, text)
    redacted = _SECRET_KV_RE.sub(r"\1=<redacted>", redacted)
    return redacted


# =====================================================================
# Response building
# =====================================================================


def _error_body(
    *,
    error_type: str,
    message: str,
    correlation_id: str,
    variable: str | None = None,
    field: str | None = None,
) -> dict[str, Any]:
    """The single error envelope every handler produces."""
    payload: dict[str, Any] = {
        "type": error_type,
        "message": message,
        "correlation_id": correlation_id,
    }
    if variable is not None:
        payload["variable"] = variable
    if field is not None:
        payload["field"] = field
    return {"error": payload}


def _json_error(
    body: dict[str, Any],
    *,
    status_code: int,
    correlation_id: str,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=body,
        headers={CORRELATION_ID_HEADER: correlation_id},
    )


def _first_field(errors: list[dict[str, Any]]) -> str | None:
    """The dotted location of the first error across pydantic/request errors."""
    for error in errors or []:
        loc = error.get("loc") or ()
        parts = [str(part) for part in loc]
        if parts:
            return ".".join(parts)
    return None


def _validation_errors(exc: Exception) -> list[dict[str, Any]]:
    """The structured errors of a request/pydantic validation failure, if any.

    Deliberately returns only ``loc``-bearing dicts and never the ``input`` a
    pydantic error carries: the rejected value must not reach the response.
    """
    if isinstance(exc, (RequestValidationError, ValidationError)):
        return [dict(error) for error in exc.errors()]
    return []


# =====================================================================
# The three handlers
# =====================================================================


async def handle_config_error(request: Request, exc: Exception) -> Response:
    """A configuration fault we detected: name the variable, never a DSN."""
    cid = ensure_correlation_id()
    variable: str | None = getattr(exc, "variable", None)
    message = redact_secrets(str(exc))
    log.error(
        "config error [correlation_id=%s] %s: %s (variable=%s, %s %s)",
        cid,
        type(exc).__name__,
        message,
        variable,
        request.method,
        request.url.path,
    )
    return _json_error(
        _error_body(
            error_type="config_error",
            message=message,
            correlation_id=cid,
            variable=variable,
        ),
        status_code=CONFIG_ERROR_STATUS,
        correlation_id=cid,
    )


async def handle_request_validation_error(request: Request, exc: Exception) -> Response:
    """A request that failed validation: name the field, echo no input."""
    cid = ensure_correlation_id()
    field = _first_field(_validation_errors(exc))
    log.warning(
        "request validation failed [correlation_id=%s] %s %s (field=%s)",
        cid,
        request.method,
        request.url.path,
        field,
    )
    return _json_error(
        _error_body(
            error_type="validation_error",
            message="request validation failed",
            correlation_id=cid,
            field=field,
        ),
        status_code=VALIDATION_ERROR_STATUS,
        correlation_id=cid,
    )


async def handle_pydantic_validation_error(
    request: Request, exc: Exception
) -> Response:
    """A pydantic ``ValidationError`` raised outside request binding."""
    cid = ensure_correlation_id()
    field = _first_field(_validation_errors(exc))
    log.warning(
        "model validation failed [correlation_id=%s] %s %s (field=%s)",
        cid,
        request.method,
        request.url.path,
        field,
    )
    return _json_error(
        _error_body(
            error_type="validation_error",
            message="validation failed",
            correlation_id=cid,
            field=field,
        ),
        status_code=VALIDATION_ERROR_STATUS,
        correlation_id=cid,
    )


async def handle_unexpected_error(request: Request, exc: Exception) -> Response:
    """Anything else: a 500 carrying the correlation id and nothing else.

    The traceback goes to the log next to the same id; the response body carries
    no exception type, no message and no stack frame.
    """
    cid = ensure_correlation_id()
    log.error(
        "unhandled exception [correlation_id=%s] %s %s: %s",
        cid,
        request.method,
        request.url.path,
        type(exc).__name__,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return _json_error(
        _error_body(
            error_type="internal_error",
            message=GENERIC_MESSAGE,
            correlation_id=cid,
        ),
        status_code=INTERNAL_ERROR_STATUS,
        correlation_id=cid,
    )


# =====================================================================
# Middleware
# =====================================================================


def _inbound_correlation_id(scope: dict[str, Any]) -> str | None:
    headers = {k.lower(): v for k, v in (scope.get("headers") or [])}
    for name in INBOUND_ID_HEADERS:
        raw = headers.get(name.encode())
        if raw:
            value = raw.decode("latin-1").strip()
            if value:
                return value
    return None


class CorrelationIdMiddleware:
    """Set :data:`correlation_id_var` per request and stamp the response.

    Pure ASGI so it neither re-wraps the request nor swallows the response an
    exception handler produced.  An inbound id is honoured; otherwise one is
    minted.  The header is only added if a handler has not already set it.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        cid = _inbound_correlation_id(scope) or new_correlation_id()
        token = correlation_id_var.set(cid)

        async def send_with_header(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                raw = list(message.get("headers") or [])
                name = CORRELATION_ID_HEADER.lower().encode()
                if not any(k.lower() == name for k, _ in raw):
                    raw.append((name, cid.encode("latin-1")))
                message = {**message, "headers": raw}
            await send(message)

        try:
            await self.app(scope, receive, send_with_header)
        finally:
            correlation_id_var.reset(token)


# =====================================================================
# Wiring
# =====================================================================


def add_correlation_middleware(app: FastAPI) -> None:
    """Install :class:`CorrelationIdMiddleware` as the outermost layer."""
    app.add_middleware(CorrelationIdMiddleware)


def _error_page(status_code: int, title: str, message: str) -> str:
    """Standalone HTML for a browser-visible HTTP error (no template context)."""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{status_code} — {title} — SpotRecap</title>"
        "<style>"
        "body{margin:0;min-height:100vh;display:grid;place-items:center;"
        "background:#121212;color:#e8e8e8;font:16px/1.5 system-ui,sans-serif}"
        ".box{max-width:32rem;padding:2rem;text-align:center}"
        "h1{font-size:3rem;margin:0 0 .25rem;color:#1db954}"
        "a{color:#1db954}"
        '</style></head><body><div class="box">'
        f"<h1>{status_code}</h1><p><strong>{title}</strong></p>"
        f'<p>{message}</p><p><a href="/">Back to the dashboard</a></p>'
        "</div></body></html>"
    )


async def handle_http_exception(request: Request, exc: Exception) -> Response:
    """Router HTTP errors (404/405): a page for a browser, JSON for the API.

    FastAPI's default answers every HTTPException with ``{"detail": ...}``.
    That is the right contract for ``/api/*`` and the wrong one for a page:
    a dead link in a browser showed the raw JSON body.  Browsers advertise
    ``text/html`` in ``Accept`` (curl and scripts do not), so one handler can
    render both without changing what API callers see.
    """
    if not isinstance(exc, StarletteHTTPException):
        return await handle_unexpected_error(request, exc)
    path = request.url.path
    accept = (request.headers.get("accept") or "").lower()
    headers = getattr(exc, "headers", None)
    if (
        not path.startswith("/api/")
        and "text/html" in accept
        and exc.status_code in (404, 405)
    ):
        title, message = {
            404: ("Page not found", "That page does not exist."),
            405: ("Method not allowed", "That action is not supported here."),
        }[exc.status_code]
        return HTMLResponse(
            _error_page(exc.status_code, title, message),
            status_code=exc.status_code,
            headers=headers,
        )
    return JSONResponse(
        {"detail": exc.detail}, status_code=exc.status_code, headers=headers
    )


def register_error_handlers(app: FastAPI) -> None:
    """Wire the typed answers onto *app*.

    ``ConfigError`` is registered as the base class so all five subclasses are
    covered; ``RequestValidationError`` and pydantic's ``ValidationError`` both
    answer ``422``; ``Exception`` is the catch-all ``500``.
    """
    app.add_exception_handler(StarletteHTTPException, handle_http_exception)
    app.add_exception_handler(ConfigError, handle_config_error)
    app.add_exception_handler(RequestValidationError, handle_request_validation_error)
    app.add_exception_handler(ValidationError, handle_pydantic_validation_error)
    app.add_exception_handler(Exception, handle_unexpected_error)


__all__ = [
    "CONFIG_ERROR_STATUS",
    "CORRELATION_ID_HEADER",
    "CorrelationIdFilter",
    "CorrelationIdFormatter",
    "CorrelationIdMiddleware",
    "GENERIC_MESSAGE",
    "INTERNAL_ERROR_STATUS",
    "INBOUND_ID_HEADERS",
    "VALIDATION_ERROR_STATUS",
    "add_correlation_middleware",
    "correlation_id_var",
    "ensure_correlation_id",
    "get_correlation_id",
    "handle_config_error",
    "handle_http_exception",
    "handle_pydantic_validation_error",
    "handle_request_validation_error",
    "handle_unexpected_error",
    "install_correlation_logging",
    "new_correlation_id",
    "redact_secrets",
    "register_error_handlers",
]
