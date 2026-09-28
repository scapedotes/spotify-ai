"""Two series and one log line per request — every request, whatever its fate.

Roadmap I-13's first half is *"request counts and latencies"*; this is where they
come from.  The middleware is deliberately the **outermost** layer in
``create_app``: a request the session gate turned away with a 302 is still a
request an operator has to be able to see, and a route that raised before any
handler ran still has to appear in the counts.  Sitting outside the error
handlers costs nothing here, because this layer reads the correlation id from
the header the correlation middleware (roadmap I-5) stamps on the response
rather than from the context variable — by the time this layer resumes, the
context variable has been reset, and a middleware that invented its own id would
produce a log line nobody can join to the response the caller got.

What it records
---------------
* ``spotify_http_requests_total{method, route, status}`` — a counter per route
  *template*, so a path carrying an id cannot mint a series per id.
* ``spotify_http_request_duration_seconds{method, route}`` — a histogram,
  observed when the response **starts**: for a streamed response that is time to
  first byte, for any other response it is the whole request.
* one ``http.request`` span, open for the whole request, so the route's own
  spans (``chat.turn``, ``db.query``, ``llm.invoke``) nest under it and the
  trace reads as one tree rather than as four unrelated lines.  Its duration is
  the request's, end to end — including a stream's body, which is why the
  histogram above and this span answer different questions and both are worth
  having.  ``ttfb_ms`` on the span says which is which.
* one ``http.request`` log line with ``method``, ``route``, ``status``,
  ``duration_ms``, ``ttfb_ms`` and the correlation id as fields.

A request that never sent a response start — the route raised first — is counted
once, as ``500``, at the end, and still gets its span and its line.
"""

import logging
import time
from typing import Any

from spotify_ai.observability.correlation import (
    CORRELATION_ID_HEADER,
    get_correlation_id,
)
from spotify_ai.observability.logging import log_event
from spotify_ai.observability.metrics import (
    HTTP_REQUEST_DURATION_SECONDS,
    HTTP_REQUESTS_TOTAL,
    global_metrics,
)
from spotify_ai.observability.tracing import STATUS_ERROR, SpanHandle, span

logger = logging.getLogger("spotify_ai.observability.requests")

#: The ``route`` label for a request that matched no route (a 404, or a path
#: rejected before routing).  A literal, because every unmatched path must share
#: one series rather than one per path an attacker tries.
UNMATCHED_ROUTE = "<unmatched>"

#: Status used when the app raised before sending anything.
DEFAULT_STATUS = 500

#: The content type of a streamed response, whose histogram observation is time
#: to first byte rather than the length of the whole stream.
SSE_CONTENT_TYPE = "text/event-stream"


def _route_label(scope: dict[str, Any]) -> str:
    """The matched route's *template* — ``/api/chat/{session_id}``, not the path.

    A response that no route produced — a 404 for a path nobody maps, a redirect
    from a middleware that turned the request away — has no template, and its
    path is not allowed to become a label: an operator needs one series for
    "everything that did not match", not one series per path an attacker tries.
    """
    route = scope.get("route")
    template = getattr(route, "path", None)
    if template:
        return str(template)
    return UNMATCHED_ROUTE


def _header(message: dict[str, Any], name: str) -> str | None:
    """Read one response header, case-insensitively, from a raw ASGI message."""
    wanted = name.lower().encode()
    for key, value in message.get("headers") or []:
        if key.lower() == wanted:
            return value.decode("latin-1")
    return None


class RequestObservabilityMiddleware:
    """Pure ASGI: it wraps the send channel and records on the way out."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        state: dict[str, Any] = {
            "status": DEFAULT_STATUS,
            "correlation_id": None,
            "content_type": None,
            "ttfb": None,
            "counted": False,
        }

        async def send_with_capture(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                state["status"] = int(message.get("status", DEFAULT_STATUS))
                state["correlation_id"] = _header(message, CORRELATION_ID_HEADER)
                state["content_type"] = _header(message, "content-type")
                state["ttfb"] = time.perf_counter() - started
                self._count(scope, state, state["ttfb"])
            await send(message)

        with span(
            "http.request",
            method=str(scope.get("method") or "GET"),
            path=str(scope.get("path") or ""),
        ) as handle:
            try:
                await self.app(scope, receive, send_with_capture)
            finally:
                # In a finally so a request that raised — and therefore never
                # sent a response start — is still counted, as 500, and still
                # gets a span and a line.
                elapsed = time.perf_counter() - started
                self._count(scope, state, elapsed)
                self._finish(scope, state, handle, elapsed)

    def _count(
        self, scope: dict[str, Any], state: dict[str, Any], seconds: float
    ) -> None:
        """The counter and the histogram — once per request, never twice."""
        if state["counted"]:
            return
        state["counted"] = True
        try:
            method = str(scope.get("method") or "GET")
            route = _route_label(scope)
            global_metrics.increment(
                HTTP_REQUESTS_TOTAL,
                labels={
                    "method": method,
                    "route": route,
                    "status": str(int(state["status"])),
                },
            )
            global_metrics.observe(
                HTTP_REQUEST_DURATION_SECONDS,
                seconds,
                labels={"method": method, "route": route},
            )
        except Exception:  # instrumentation must never fail a request
            logger.debug("could not count a request", exc_info=True)

    def _finish(
        self,
        scope: dict[str, Any],
        state: dict[str, Any],
        handle: SpanHandle,
        elapsed: float,
    ) -> None:
        """Name the span and log the line.  Never raises."""
        try:
            method = str(scope.get("method") or "GET")
            route = _route_label(scope)
            status = int(state["status"])
            correlation_id = state["correlation_id"] or get_correlation_id() or "-"
            streaming = str(state["content_type"] or "").startswith(SSE_CONTENT_TYPE)
            ttfb = state["ttfb"] if state["ttfb"] is not None else elapsed
            # The span outlives the correlation middleware, so it is *told* the
            # id the response carried instead of reading a context that was
            # already reset by the time this line runs.
            handle.correlation_id = correlation_id
            handle.set_attribute("route", route)
            handle.set_attribute("status", status)
            handle.set_attribute("stream", streaming)
            handle.set_attribute("ttfb_ms", round(ttfb * 1000, 3))
            if status >= 500:
                handle.set_status(STATUS_ERROR)

            log_event(
                logger,
                logging.INFO,
                "http.request",
                method=method,
                route=route,
                status=status,
                duration_ms=round(elapsed * 1000, 1),
                ttfb_ms=round(ttfb * 1000, 1),
                correlation_id=correlation_id,
            )
        except Exception:  # instrumentation must never fail a request
            logger.debug("could not finish a request record", exc_info=True)


def add_request_observability(app: Any) -> None:
    """Install the middleware.  Call it *last* so it is the outermost layer."""
    app.add_middleware(RequestObservabilityMiddleware)


__all__ = [
    "DEFAULT_STATUS",
    "SSE_CONTENT_TYPE",
    "UNMATCHED_ROUTE",
    "RequestObservabilityMiddleware",
    "add_request_observability",
]
