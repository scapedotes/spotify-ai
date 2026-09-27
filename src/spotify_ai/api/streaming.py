"""Streaming lifecycle for the SSE chat path — roadmap **I-12**.

The streamed chat (``POST /api/chat/query``) is a long-lived HTTP response: a
client can vanish at any moment, an upstream model call can stall, and Cloud Run
kills every request at a hard **3600 s** ceiling.  This module owns the four
things that make that survivable, and nothing else:

1. **Heartbeats** — an idle stream emits an SSE comment (``: hb <ts>``) every
   :func:`heartbeat_seconds`, so proxies and the browser keep the connection
   open and a client can tell a live-but-quiet stream from a dead one.
2. **Client-abort handling** — a disconnect is *detected* (sse-starlette's
   ``client_close_handler_callable`` fires on the ASGI ``http.disconnect``
   message) and the response generator is cancelled, so upstream work stops
   instead of running to completion for a client that is gone.
3. **Connection accounting** — every stream opens and closes one record in
   :data:`stream_connections`; the snapshot (active/opened/closed/aborted plus
   the last few records) is surfaced on ``GET /api/system/status``, so a leak is
   a number that fails to return to zero rather than a hunch.
4. **The 3600 s Cloud Run ceiling** — the stream never reaches it.  Cloud Run's
   hard request ceiling is :data:`CLOUD_RUN_MAX_REQUEST_SECONDS` (3600 s) and a
   request that hits it is killed without any terminal bytes.  So the app
   self-terminates at :func:`max_stream_seconds` (default 3300 s, i.e. 300 s of
   headroom) and tells the client *why*:

   boundary behaviour, exactly — when the deadline is reached the stream emits
   ``data: {"type": "done", "content": "stream deadline reached at <N>s ..."}``
   and then closes cleanly with a normal end-of-response (no reset, no 5xx, no
   truncated event).  The client sees a well-formed ``done`` event, the
   connection closes normally, and the client is expected to POST again to
   continue.  Nothing is silently cut off mid-event.

Configuration is read from the environment per request (never cached at import):
``STREAM_HEARTBEAT_SECONDS`` (default 15) and ``STREAM_MAX_SECONDS`` (default
3300, clamped below the Cloud Run ceiling with a warning if an operator sets it
too high).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from sse_starlette import ServerSentEvent

logger = logging.getLogger(__name__)

#: Cloud Run's hard per-request ceiling: at this age the platform kills the
#: request with no terminal bytes, so the application must always finish first.
CLOUD_RUN_MAX_REQUEST_SECONDS = 3600.0

#: Headroom kept below :data:`CLOUD_RUN_MAX_REQUEST_SECONDS` so the terminal
#: event is written before the platform cuts the request.
DEFAULT_DEADLINE_GRACE_SECONDS = 300.0

DEFAULT_HEARTBEAT_SECONDS = 15.0
DEFAULT_MAX_STREAM_SECONDS = (
    CLOUD_RUN_MAX_REQUEST_SECONDS - DEFAULT_DEADLINE_GRACE_SECONDS
)

ENV_HEARTBEAT_SECONDS = "STREAM_HEARTBEAT_SECONDS"
ENV_MAX_STREAM_SECONDS = "STREAM_MAX_SECONDS"

#: Reasons a stream connection can close, as recorded in the accounting snapshot.
REASON_COMPLETE = "complete"
REASON_CLIENT_ABORT = "client_abort"
REASON_DEADLINE = "deadline"
REASON_ERROR = "error"

_RECENT_LIMIT = 5


def _env_float(name: str, default: float) -> float:
    """Read a positive float from the environment, ignoring junk with a warning."""
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw)
    except TypeError, ValueError:
        logger.warning("stream.config.invalid %s=%r — using %s", name, raw, default)
        return default
    if value <= 0:
        logger.warning(
            "stream.config.non_positive %s=%r — using %s", name, raw, default
        )
        return default
    return value


def heartbeat_seconds() -> float:
    """SSE heartbeat interval in seconds (``STREAM_HEARTBEAT_SECONDS``, default 15)."""
    return _env_float(ENV_HEARTBEAT_SECONDS, DEFAULT_HEARTBEAT_SECONDS)


def max_stream_seconds() -> float:
    """How long a single stream may live, in seconds.

    Defaults to :data:`DEFAULT_MAX_STREAM_SECONDS` (3300 s, 300 s below the
    Cloud Run ceiling).  A configured value at or above
    :data:`CLOUD_RUN_MAX_REQUEST_SECONDS` cannot be honoured — the platform
    would kill the request before the app could say goodbye — so it is clamped
    to ``ceiling - 1 s`` and logged.
    """
    value = _env_float(ENV_MAX_STREAM_SECONDS, DEFAULT_MAX_STREAM_SECONDS)
    if value >= CLOUD_RUN_MAX_REQUEST_SECONDS:
        clamped = CLOUD_RUN_MAX_REQUEST_SECONDS - 1.0
        logger.warning(
            "stream.config.above_cloud_run_ceiling %s=%s ceiling=%s clamped=%s",
            ENV_MAX_STREAM_SECONDS,
            value,
            CLOUD_RUN_MAX_REQUEST_SECONDS,
            clamped,
        )
        return clamped
    return value


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class ConnectionRecord:
    """One streamed response's connection, from open to close."""

    id: str
    session_id: str
    opened_at_monotonic: float
    opened_at: str
    closed_at: Optional[str] = None
    duration_s: Optional[float] = None
    reason: str = ""
    aborted: bool = False
    messages_sent: int = 0

    def as_dict(self, now: Optional[float] = None) -> Dict[str, Any]:
        """Serialisable view; ``duration_s`` ticks while the record is open."""
        if self.duration_s is not None:
            duration = self.duration_s
        else:
            duration = (
                now if now is not None else time.monotonic()
            ) - self.opened_at_monotonic
        return {
            "id": self.id,
            "session_id": self.session_id,
            "opened_at": self.opened_at,
            "closed_at": self.closed_at,
            "duration_s": round(duration, 3),
            "reason": self.reason,
            "aborted": self.aborted,
            "messages_sent": self.messages_sent,
        }


class StreamConnectionRegistry:
    """Thread-safe accounting for every streamed response the process serves.

    ``active`` must return to zero when a client aborts: that is the leak check.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: Dict[str, ConnectionRecord] = {}
        self._recent: List[ConnectionRecord] = []
        self._total_opened = 0
        self._total_closed = 0
        self._total_aborted = 0
        self._peak_active = 0

    # -- lifecycle ---------------------------------------------------------
    def open(
        self, session_id: str, connection_id: Optional[str] = None
    ) -> ConnectionRecord:
        """Register a new stream connection and return its record."""
        record = ConnectionRecord(
            id=connection_id or uuid.uuid4().hex[:12],
            session_id=session_id,
            opened_at_monotonic=time.monotonic(),
            opened_at=_now_iso(),
        )
        with self._lock:
            self._active[record.id] = record
            self._total_opened += 1
            self._peak_active = max(self._peak_active, len(self._active))
            active = len(self._active)
        logger.info(
            "stream.connection.opened id=%s session=%s active=%d",
            record.id,
            record.session_id,
            active,
        )
        return record

    def mark_aborted(self, connection_id: str) -> bool:
        """Flag an open connection as client-aborted.  Idempotent.

        Returns ``True`` when an open record was found and flagged.  A record
        that has already closed is flagged too (the disconnect callback can race
        the generator's cancellation), but the flag alone never changes the
        active count — only :meth:`close` does, exactly once.
        """
        with self._lock:
            record = self._active.get(connection_id)
            if record is not None and not record.aborted:
                record.aborted = True
                self._total_aborted += 1
                found = True
            else:
                found = False
        if found:
            logger.warning(
                "stream.abort.detected id=%s session=%s active=%d",
                connection_id,
                record.session_id if record else "?",
                self.active_count,
            )
        return found

    def close(self, record: ConnectionRecord, reason: str) -> Optional[Dict[str, Any]]:
        """Close a stream connection exactly once and log the accounting line.

        Returns the record as a dict (or ``None`` if it was already closed).
        """
        with self._lock:
            if self._active.pop(record.id, None) is None:
                logger.debug(
                    "stream.connection.close_ignored id=%s reason=%s", record.id, reason
                )
                return None
            if record.aborted and reason == REASON_COMPLETE:
                reason = REASON_CLIENT_ABORT
            record.duration_s = time.monotonic() - record.opened_at_monotonic
            record.closed_at = _now_iso()
            record.reason = reason
            self._total_closed += 1
            self._recent.append(record)
            if len(self._recent) > _RECENT_LIMIT:
                self._recent.pop(0)
            active = len(self._active)
        logger.info(
            "stream.connection.closed id=%s session=%s reason=%s aborted=%s "
            "duration_s=%.3f messages=%d active=%d",
            record.id,
            record.session_id,
            reason,
            record.aborted,
            record.duration_s or 0.0,
            record.messages_sent,
            active,
        )
        return record.as_dict()

    # -- observation -------------------------------------------------------
    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._active)

    def snapshot(self) -> Dict[str, Any]:
        """Accounting snapshot: counters, live records and the last few closes."""
        now = time.monotonic()
        with self._lock:
            active_ids = list(self._active)
            counters = {
                "active": len(self._active),
                "peak_active": self._peak_active,
                "total_opened": self._total_opened,
                "total_closed": self._total_closed,
                "total_aborted": self._total_aborted,
            }
            recent = [r.as_dict(now) for r in self._recent]
            longest_open = max(
                (now - r.opened_at_monotonic for r in self._active.values()),
                default=0.0,
            )
        return {
            **counters,
            "longest_open_seconds": round(longest_open, 3),
            "cloud_run_ceiling_seconds": CLOUD_RUN_MAX_REQUEST_SECONDS,
            "max_stream_seconds": max_stream_seconds(),
            "heartbeat_seconds": heartbeat_seconds(),
            "active_ids": active_ids,
            "recent": recent,
        }

    def reset(self) -> None:
        """Drop all accounting state (tests only)."""
        with self._lock:
            self._active.clear()
            self._recent.clear()
            self._total_opened = 0
            self._total_closed = 0
            self._total_aborted = 0
            self._peak_active = 0


#: Process-wide stream accounting, read by ``GET /api/system/status``.
stream_connections = StreamConnectionRegistry()


@dataclass
class StreamLifecycle:
    """Per-response streaming policy: heartbeat, deadline, accounting.

    Created by the route (before the response body starts) and driven by the
    generator, so the heartbeat and deadline are configured even for a stream
    that never gets to iterate.
    """

    session_id: str
    heartbeat_seconds: float = field(default_factory=heartbeat_seconds)
    max_seconds: float = field(default_factory=max_stream_seconds)
    started_at_monotonic: float = field(default_factory=time.monotonic)
    abort_requested: bool = False
    record: Optional[ConnectionRecord] = None
    _closed: bool = False

    # -- deadline ----------------------------------------------------------
    @property
    def deadline_monotonic(self) -> float:
        return self.started_at_monotonic + self.max_seconds

    def seconds_remaining(self) -> float:
        return self.deadline_monotonic - time.monotonic()

    def expired(self) -> bool:
        return self.seconds_remaining() <= 0

    def deadline_content(self) -> str:
        """Client-visible explanation of why the stream ended early."""
        return (
            f"stream deadline reached at {self.max_seconds:g}s "
            f"(Cloud Run request ceiling {CLOUD_RUN_MAX_REQUEST_SECONDS:g}s); "
            "reconnect to continue"
        )

    # -- heartbeat ---------------------------------------------------------
    def ping(self) -> ServerSentEvent:
        """The heartbeat frame: an SSE comment, invisible to the client's parser.

        The timestamp carries milliseconds so the interval between two frames is
        measurable from the bytes alone.
        """
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        return ServerSentEvent(comment=f"hb {stamp}")

    # -- accounting --------------------------------------------------------
    def open_connection(self) -> ConnectionRecord:
        self.record = stream_connections.open(self.session_id)
        if self.abort_requested:
            stream_connections.mark_aborted(self.record.id)
        return self.record

    def record_message(self, count: int = 1) -> None:
        if self.record is not None:
            self.record.messages_sent += count

    def close(self, reason: str) -> Optional[Dict[str, Any]]:
        if self._closed or self.record is None:
            return None
        self._closed = True
        if self.abort_requested and reason == REASON_COMPLETE:
            reason = REASON_CLIENT_ABORT
        return stream_connections.close(self.record, reason)

    # -- abort detection ---------------------------------------------------
    async def on_client_close(self, message: Any = None) -> None:
        """sse-starlette's disconnect hook: fires on the ASGI ``http.disconnect``."""
        self.abort_requested = True
        if self.record is not None:
            stream_connections.mark_aborted(self.record.id)
        else:
            logger.warning(
                "stream.abort.detected session=%s (before the body started)",
                self.session_id,
            )

    async def client_disconnected(self, request: Any) -> bool:
        """Best-effort ``Request.is_disconnected()`` probe (ASGI servers only)."""
        is_disconnected = getattr(request, "is_disconnected", None)
        if is_disconnected is None:
            return False
        try:
            return bool(await is_disconnected())
        except Exception:  # pragma: no cover - transport-specific
            return False


__all__ = [
    "CLOUD_RUN_MAX_REQUEST_SECONDS",
    "DEFAULT_HEARTBEAT_SECONDS",
    "DEFAULT_MAX_STREAM_SECONDS",
    "ConnectionRecord",
    "StreamConnectionRegistry",
    "StreamLifecycle",
    "REASON_CLIENT_ABORT",
    "REASON_COMPLETE",
    "REASON_DEADLINE",
    "REASON_ERROR",
    "heartbeat_seconds",
    "max_stream_seconds",
    "stream_connections",
]
