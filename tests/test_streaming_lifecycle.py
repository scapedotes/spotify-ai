"""Streaming lifecycle for the SSE chat path — roadmap **I-12**.

Four properties, each asserted against real behaviour rather than a comment:

1. **Heartbeats** — an idle stream writes ``: hb <ts>`` comment frames on the
   configured interval; the bytes are parsed here and the interval is *measured*
   from the timestamps inside them.
2. **Client abort** — the ASGI ``http.disconnect`` is delivered mid-stream (the
   real disconnect path; ``TestClient`` buffers and never disconnects, so the
   abort tests drive the app at the ASGI level), the upstream model call is
   cancelled instead of running to completion, and the connection record is
   closed with ``reason=client_abort``.
3. **Connection accounting** — active must return to zero; the snapshot that
   ``GET /api/system/status`` exposes is the leak check.
4. **The 3600 s Cloud Run ceiling** — the deadline is real behaviour, not a
   comment: a stream that would outlive its budget emits one well-formed
   terminal ``done`` event naming the ceiling and then closes normally, with the
   default kept strictly below Cloud Run's hard limit.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from spotify_ai.api import streaming
from spotify_ai.api.streaming import (
    CLOUD_RUN_MAX_REQUEST_SECONDS,
    DEFAULT_HEARTBEAT_SECONDS,
    DEFAULT_MAX_STREAM_SECONDS,
    REASON_CLIENT_ABORT,
    REASON_DEADLINE,
    StreamConnectionRegistry,
    heartbeat_seconds,
    max_stream_seconds,
    stream_connections,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def fresh_accounting():
    """Deterministic counters for every test in this module."""
    stream_connections.reset()
    yield
    stream_connections.reset()


@pytest.fixture
def mock_services():
    """A ChatServices whose AI dependencies never touch the network."""
    with (
        patch("spotify_ai.ai.routes.LLMClient"),
        patch("spotify_ai.ai.routes.EmbeddingService"),
        patch("spotify_ai.ai.routes.MemoryStore"),
        patch("spotify_ai.ai.routes.MemoryExtractor"),
        patch("spotify_ai.ai.routes.MemoryInjector"),
        patch("spotify_ai.ai.routes.NaturalLanguageQueryEngine"),
        patch("spotify_ai.ai.routes.HybridRecommender"),
        patch("spotify_ai.ai.routes.Router"),
        patch("spotify_ai.ai.routes.build_background_client"),
    ):
        from spotify_ai.ai.routes import create_chat_services

        services = create_chat_services()

    services.router = MagicMock()
    services.router.route = AsyncMock()
    services.router.generate_response = AsyncMock()
    services.memory_injector = MagicMock()
    services.memory_injector.inject = AsyncMock(return_value=[])
    services.memory_extractor = MagicMock()
    services.memory_extractor.extract = AsyncMock()
    return services


@pytest.fixture
def client(mock_services):
    from spotify_ai.api.main import create_app

    app = create_app()
    app.state.chat_services = mock_services
    return TestClient(app)


def _handler_result(answer: "str | None" = "ok"):
    from spotify_ai.ai.handlers import HandlerResult, Intent

    return HandlerResult(
        intent=Intent.QUERY_DB, context={"result": "mocked"}, answer=answer
    )


def _intent_result():
    from spotify_ai.ai.handlers import Intent, IntentResult

    return IntentResult(
        intent=Intent.QUERY_DB, confidence=0.9, params={"question": "q"}
    )


class SlowUpstream:
    """A stand-in for the real model call: slow, and reports cancellation."""

    def __init__(self, seconds: float = 5.0) -> None:
        self.seconds = seconds
        self.calls = 0
        self.completed = False
        self.cancelled = threading.Event()
        self.started = threading.Event()

    async def route(self, *args, **kwargs):
        self.calls += 1
        self.started.set()
        try:
            await asyncio.sleep(self.seconds)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        self.completed = True
        return _intent_result(), _handler_result()


def _asgi_scope(body: bytes) -> dict:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/chat/query",
        "raw_path": b"/api/chat/query",
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"test"), (b"content-type", b"application/json")],
        "client": ("127.0.0.1", 51234),
        "server": ("test", 80),
        "state": {},
    }


def _run_asgi_stream(
    mock_services,
    payload: dict,
    *,
    disconnect: str = "mid_stream",
    timeout: float = 8.0,
) -> tuple[list, float]:
    """Drive the real app as an ASGI server would, and disconnect for real.

    ``disconnect="mid_stream"`` waits for the first body bytes to be written and
    then reports ``http.disconnect`` — the exact message uvicorn sends when a
    client closes the socket.  ``disconnect="immediate"`` disconnects before the
    body starts.

    ``disconnect="never"`` leaves the connection open so the stream runs to
    completion on its own (used for heartbeat cadence).

    Returns ``(sent_messages, elapsed_seconds)``.
    """
    from spotify_ai.api.main import create_app

    app = create_app()
    app.state.chat_services = mock_services

    sent: list = []
    received: list = []
    body = json.dumps(payload).encode()

    async def run() -> float:
        ready = asyncio.Event()
        first_request = {"served": False}

        async def receive():
            if not first_request["served"]:
                first_request["served"] = True
                if disconnect == "immediate":
                    return {"type": "http.disconnect"}
                return {"type": "http.request", "body": body, "more_body": False}
            if disconnect == "after_request":
                received.append("http.disconnect")
                return {"type": "http.disconnect"}
            if disconnect == "never":
                await asyncio.sleep(
                    3600
                )  # stream ends on its own; cancelled at loop end
                return {"type": "http.disconnect"}
            await ready.wait()
            received.append("http.disconnect")
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)
            if message["type"] == "http.response.body" and message.get("body"):
                ready.set()

        started = time.monotonic()
        try:
            await asyncio.wait_for(
                app(_asgi_scope(body), receive, send), timeout=timeout
            )
        except TimeoutError as exc:  # pragma: no cover - a hang is a failure
            elapsed = time.monotonic() - started
            raise AssertionError(
                f"app did not return within {timeout}s after disconnect (elapsed {elapsed:.2f}s)"
            ) from exc
        return time.monotonic() - started

    elapsed = asyncio.run(run())
    return sent, elapsed


def _body_bytes(sent: list) -> bytes:
    return b"".join(
        m.get("body") or b"" for m in sent if m["type"] == "http.response.body"
    )


def _heartbeat_timestamps(payload: bytes) -> list[datetime]:
    stamps = []
    for line in payload.decode().splitlines():
        if line.startswith(": hb "):
            stamps.append(datetime.fromisoformat(line[len(": hb ") :]))
    return stamps


def _data_events(payload: bytes) -> list[dict]:
    events = []
    for part in payload.decode().strip().split("\r\n\r\n"):
        for line in part.splitlines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


# ---------------------------------------------------------------------------
# 1. The 3600 s Cloud Run ceiling: configuration and documented contract
# ---------------------------------------------------------------------------


class TestCloudRunCeilingContract:
    def test_ceiling_is_the_documented_cloud_run_limit(self):
        assert CLOUD_RUN_MAX_REQUEST_SECONDS == 3600.0

    def test_default_deadline_leaves_headroom_below_the_ceiling(self):
        assert DEFAULT_MAX_STREAM_SECONDS == 3300.0
        assert DEFAULT_MAX_STREAM_SECONDS < CLOUD_RUN_MAX_REQUEST_SECONDS

    def test_default_heartbeat_is_fifteen_seconds(self):
        assert DEFAULT_HEARTBEAT_SECONDS == 15.0
        assert heartbeat_seconds() == 15.0

    def test_configured_deadline_at_the_ceiling_is_clamped(self, monkeypatch, caplog):
        """A ceiling-height deadline cannot be honoured; it is clamped, not obeyed."""
        monkeypatch.setenv("STREAM_MAX_SECONDS", "3600")
        with caplog.at_level("WARNING"):
            value = max_stream_seconds()
        assert value == CLOUD_RUN_MAX_REQUEST_SECONDS - 1.0
        assert "stream.config.above_cloud_run_ceiling" in caplog.text

    def test_configured_deadline_above_the_ceiling_is_clamped(self, monkeypatch):
        monkeypatch.setenv("STREAM_MAX_SECONDS", "9999")
        assert max_stream_seconds() == 3599.0

    def test_configured_deadline_below_the_ceiling_is_honoured(self, monkeypatch):
        monkeypatch.setenv("STREAM_MAX_SECONDS", "42.5")
        assert max_stream_seconds() == 42.5

    def test_junk_configuration_falls_back_to_the_default(self, monkeypatch):
        monkeypatch.setenv("STREAM_MAX_SECONDS", "not-a-number")
        monkeypatch.setenv("STREAM_HEARTBEAT_SECONDS", "-1")
        assert max_stream_seconds() == DEFAULT_MAX_STREAM_SECONDS
        assert heartbeat_seconds() == DEFAULT_HEARTBEAT_SECONDS

    def test_route_documents_the_ceiling_and_the_client_visible_outcome(self):
        """The boundary is a written contract on the endpoint, not a comment."""
        from spotify_ai.ai.routes import chat_query

        doc = chat_query.__doc__ or ""
        assert "3600 s Cloud Run ceiling" in doc
        assert "STREAM_MAX_SECONDS" in doc
        assert '"type": "done"' in doc or '{"type": "done"' in doc

    def test_deadline_message_names_the_deadline_and_the_ceiling(self):
        lifecycle = streaming.StreamLifecycle(session_id="s")
        content = lifecycle.deadline_content()
        assert "3300" in content
        assert "3600" in content
        assert "reconnect" in content


# ---------------------------------------------------------------------------
# 2. Heartbeats: bytes and interval
# ---------------------------------------------------------------------------


class TestHeartbeats:
    def test_idle_stream_emits_heartbeat_bytes_on_the_configured_interval(
        self, mock_services, monkeypatch
    ):
        """An idle stream (upstream still working) heartbeats: the bytes, then the interval."""
        monkeypatch.setenv("STREAM_HEARTBEAT_SECONDS", "0.3")
        monkeypatch.setenv("STREAM_MAX_SECONDS", "30")

        async def slow_probe(*_args, **_kwargs):
            # 1.2 s of "thinking": the client is idle and must see heartbeats.
            await asyncio.sleep(1.2)
            return _intent_result(), _handler_result(
                answer="answered after a quiet second"
            )

        mock_services.router.route = AsyncMock(side_effect=slow_probe)

        sent, elapsed = _run_asgi_stream(
            mock_services,
            {"question": "top tracks", "session_id": "hb"},
            disconnect="never",
            timeout=10.0,
        )
        raw = _body_bytes(sent)

        # The exact heartbeat frame, on the wire: an SSE comment frame.
        assert b": hb " in raw, raw[:80]
        assert b"\r\n\r\n" in raw

        stamps = _heartbeat_timestamps(raw)
        assert len(stamps) >= 3, (
            f"expected >=3 heartbeats in {elapsed:.2f}s, got {len(stamps)}"
        )

        gaps = [(b - a).total_seconds() for a, b in zip(stamps, stamps[1:])]
        assert gaps, "need at least two heartbeats to measure an interval"
        for gap in gaps:
            # Upper bound is scheduler jitter tolerance, not the interval itself.
            assert 0.15 <= gap <= 1.0, (
                f"heartbeat interval {gap:.3f}s is not ~0.3s: {gaps}"
            )
        mean_gap = sum(gaps) / len(gaps)
        assert 0.25 <= mean_gap <= 0.5, (
            f"mean heartbeat interval {mean_gap:.3f}s: {gaps}"
        )
        # The configured interval, not the 15 s default, is what the wire shows.
        assert mean_gap < DEFAULT_HEARTBEAT_SECONDS / 10

        # The heartbeat is a comment: it never appears as a data event.
        assert all(event["type"] != "hb" for event in _data_events(raw))
        assert _data_events(raw)[-1]["type"] == "done"
        # ...and it is not counted as a message on the connection record.
        assert stream_connections.snapshot()["recent"][-1]["messages_sent"] == 3

    def test_heartbeats_do_not_count_as_messages(self, mock_services, monkeypatch):
        monkeypatch.setenv("STREAM_HEARTBEAT_SECONDS", "0.2")
        monkeypatch.setenv("STREAM_MAX_SECONDS", "30")

        async def slow_probe(*_args, **_kwargs):
            await asyncio.sleep(0.7)
            return _intent_result(), _handler_result(answer="late")

        mock_services.router.route = AsyncMock(side_effect=slow_probe)

        sent, _elapsed = _run_asgi_stream(
            mock_services, {"question": "hi"}, disconnect="never", timeout=10.0
        )
        raw = _body_bytes(sent)
        assert len(_heartbeat_timestamps(raw)) >= 2
        snapshot = stream_connections.snapshot()
        # intent + text + done; the comment frames are not messages.
        assert snapshot["recent"][-1]["messages_sent"] == 3

    def test_heartbeat_default_when_unset(self, client, mock_services, monkeypatch):
        monkeypatch.delenv("STREAM_HEARTBEAT_SECONDS", raising=False)
        mock_services.router.route = AsyncMock(
            return_value=(_intent_result(), _handler_result(answer="fast"))
        )
        resp = client.post("/api/chat/query", json={"question": "hi"})
        assert resp.status_code == 200
        # 15 s default: a stream that finishes immediately has none, and that is fine.
        assert _heartbeat_timestamps(resp.content) == []
        assert heartbeat_seconds() == 15.0


# ---------------------------------------------------------------------------
# 3. Client abort: detected, upstream stopped, connection accounted for
# ---------------------------------------------------------------------------


class TestClientAbort:
    def test_mid_stream_disconnect_cancels_upstream_and_closes_the_record(
        self, mock_services, monkeypatch, caplog
    ):
        monkeypatch.setenv("STREAM_HEARTBEAT_SECONDS", "0.1")
        monkeypatch.setenv("STREAM_MAX_SECONDS", "30")
        upstream = SlowUpstream(seconds=5.0)
        mock_services.router.route = upstream.route

        assert stream_connections.snapshot()["active"] == 0
        before = stream_connections.snapshot()

        with caplog.at_level("INFO"):
            sent, elapsed = _run_asgi_stream(
                mock_services, {"question": "hi", "session_id": "abort-me"}
            )

        # 1. Detected, and it did not wait for the 5 s of upstream work.
        assert upstream.started.is_set(), "upstream work never started"
        assert upstream.cancelled.is_set(), "upstream work was not cancelled"
        assert not upstream.completed, (
            "upstream work ran to completion for a gone client"
        )
        assert elapsed < 2.0, f"server side was not freed promptly ({elapsed:.2f}s)"

        # 2. Bytes really went out before the abort (it is a mid-stream abort).
        assert b": hb " in _body_bytes(sent)

        # 3. Accounting: no leak, and it is recorded as a client abort.
        after = stream_connections.snapshot()
        assert after["active"] == 0
        assert after["total_aborted"] == before["total_aborted"] + 1
        assert after["total_opened"] == before["total_opened"] + 1
        assert after["total_closed"] == before["total_closed"] + 1
        assert after["active_ids"] == []
        record = after["recent"][-1]
        assert record["session_id"] == "abort-me"
        assert record["reason"] == REASON_CLIENT_ABORT
        assert record["aborted"] is True

        # 4. The evidence a human reads in the logs.
        assert "stream.abort.detected" in caplog.text
        assert "reason=client_abort" in caplog.text

    def test_disconnect_before_the_body_starts_never_runs_upstream(
        self, mock_services, monkeypatch
    ):
        monkeypatch.setenv("STREAM_HEARTBEAT_SECONDS", "0.2")
        monkeypatch.setenv("STREAM_MAX_SECONDS", "30")
        upstream = SlowUpstream(seconds=5.0)
        mock_services.router.route = upstream.route

        sent, elapsed = _run_asgi_stream(
            mock_services,
            {"question": "hi", "session_id": "gone-already"},
            disconnect="immediate",
        )

        # Starlette rejects the request before the route is reached: no stream, no
        # upstream work, and no connection record to leak.
        assert upstream.calls == 0, (
            "upstream work must not start for a client that is already gone"
        )
        assert elapsed < 2.0
        assert b": hb " not in _body_bytes(sent)
        snapshot = stream_connections.snapshot()
        assert snapshot["active"] == 0
        assert snapshot["total_opened"] == 0, (
            "no record may be opened for a stream that never started"
        )
        assert snapshot["active_ids"] == []
        assert sent[0]["status"] == 400, f"expected a rejected request, got {sent[0]}"

    def test_disconnect_after_the_request_never_does_upstream_work(
        self, mock_services, monkeypatch
    ):
        """The client is already gone: either the pre-body probe or the cancel wins — no work either way."""
        monkeypatch.setenv("STREAM_HEARTBEAT_SECONDS", "0.2")
        monkeypatch.setenv("STREAM_MAX_SECONDS", "30")
        upstream = SlowUpstream(seconds=5.0)
        mock_services.router.route = upstream.route

        sent, elapsed = _run_asgi_stream(
            mock_services,
            {"question": "hi", "session_id": "left-already"},
            disconnect="after_request",
        )

        assert elapsed < 2.0
        assert upstream.calls == 0 or upstream.cancelled.is_set()
        assert not upstream.completed
        snapshot = stream_connections.snapshot()
        assert snapshot["active"] == 0
        assert snapshot["recent"][-1]["reason"] == REASON_CLIENT_ABORT
        assert b": hb " not in _body_bytes(sent)

    def test_repeated_aborts_never_leave_an_active_connection(
        self, mock_services, monkeypatch
    ):
        """Ten aborted streams in a row: the active count still ends at zero."""
        monkeypatch.setenv("STREAM_HEARTBEAT_SECONDS", "0.1")
        monkeypatch.setenv("STREAM_MAX_SECONDS", "30")
        for i in range(10):
            upstream = SlowUpstream(seconds=3.0)
            mock_services.router.route = upstream.route
            _run_asgi_stream(
                mock_services, {"question": "hi", "session_id": f"abort-{i}"}
            )

        snapshot = stream_connections.snapshot()
        assert snapshot["active"] == 0
        assert snapshot["total_opened"] == 10
        assert snapshot["total_closed"] == 10
        assert snapshot["total_aborted"] == 10
        assert snapshot["peak_active"] == 1

    def test_pre_body_probe_reads_is_disconnected_defensively(self):
        """The probe never raises, whatever the transport offers."""
        lifecycle = streaming.StreamLifecycle(session_id="s")

        class Gone:
            async def is_disconnected(self):
                return True

        class Here:
            async def is_disconnected(self):
                return False

        class Broken:
            async def is_disconnected(self):
                raise RuntimeError("transport said no")

        class Legacy:
            pass

        assert asyncio.run(lifecycle.client_disconnected(Gone())) is True
        assert asyncio.run(lifecycle.client_disconnected(Here())) is False
        assert asyncio.run(lifecycle.client_disconnected(Broken())) is False
        assert asyncio.run(lifecycle.client_disconnected(Legacy())) is False

    def test_happy_path_stream_leaves_no_open_connection(
        self, client, mock_services, monkeypatch
    ):
        monkeypatch.setenv("STREAM_MAX_SECONDS", "30")
        mock_services.router.route = AsyncMock(
            return_value=(_intent_result(), _handler_result(answer="done"))
        )
        resp = client.post(
            "/api/chat/query", json={"question": "hi", "session_id": "happy"}
        )
        assert resp.status_code == 200
        snapshot = stream_connections.snapshot()
        assert snapshot["active"] == 0
        assert snapshot["recent"][-1]["reason"] == "complete"


# ---------------------------------------------------------------------------
# 4. Accounting: the registry itself, and its exposure over HTTP
# ---------------------------------------------------------------------------


class TestConnectionAccounting:
    def test_open_counts_and_close_releases(self):
        registry = StreamConnectionRegistry()
        record = registry.open("s1")
        assert registry.active_count == 1
        assert registry.snapshot()["peak_active"] == 1

        closed = registry.close(record, "complete")
        assert closed is not None
        assert registry.active_count == 0
        snapshot = registry.snapshot()
        assert snapshot["total_opened"] == 1
        assert snapshot["total_closed"] == 1
        assert snapshot["recent"][-1]["duration_s"] >= 0

    def test_close_is_idempotent(self):
        registry = StreamConnectionRegistry()
        record = registry.open("s1")
        assert registry.close(record, "complete") is not None
        assert registry.close(record, "complete") is None
        assert registry.snapshot()["total_closed"] == 1

    def test_abort_flag_wins_over_a_complete_reason(self):
        registry = StreamConnectionRegistry()
        record = registry.open("s1")
        assert registry.mark_aborted(record.id) is True
        assert registry.mark_aborted(record.id) is False  # idempotent
        closed = registry.close(record, "complete")
        assert closed is not None
        assert closed["reason"] == REASON_CLIENT_ABORT
        assert closed["aborted"] is True
        assert registry.snapshot()["total_aborted"] == 1

    def test_lifecycle_closes_once_even_if_called_twice(self):
        lifecycle = streaming.StreamLifecycle(session_id="s1")
        lifecycle.open_connection()
        assert lifecycle.close("complete") is not None
        assert lifecycle.close("complete") is None
        assert stream_connections.active_count == 0

    def test_snapshot_exposes_the_ceiling_and_the_live_configuration(self, monkeypatch):
        monkeypatch.setenv("STREAM_MAX_SECONDS", "120")
        monkeypatch.setenv("STREAM_HEARTBEAT_SECONDS", "5")
        snapshot = stream_connections.snapshot()
        assert snapshot["cloud_run_ceiling_seconds"] == 3600.0
        assert snapshot["max_stream_seconds"] == 120.0
        assert snapshot["heartbeat_seconds"] == 5.0

    def test_accounting_is_visible_on_the_system_status_endpoint(
        self, client, mock_services, monkeypatch
    ):
        monkeypatch.setenv("STREAM_MAX_SECONDS", "30")
        mock_services.router.route = AsyncMock(
            return_value=(_intent_result(), _handler_result(answer="ok"))
        )
        client.post("/api/chat/query", json={"question": "hi", "session_id": "visible"})

        resp = client.get("/api/system/status")
        assert resp.status_code == 200
        streams = resp.json()["streams"]
        assert streams["active"] == 0
        assert streams["total_opened"] >= 1
        assert streams["cloud_run_ceiling_seconds"] == 3600.0
        assert streams["recent"][-1]["session_id"] == "visible"


# ---------------------------------------------------------------------------
# 5. The deadline: what actually happens at the boundary
# ---------------------------------------------------------------------------


class TestDeadlineBoundary:
    def test_stream_that_would_outlive_its_budget_ends_with_a_told_client(
        self, mock_services, monkeypatch, caplog
    ):
        """Boundary behaviour: one well-formed terminal event, then a clean close."""
        # No heartbeat first: the deadline must fire with nothing written yet.
        monkeypatch.setenv("STREAM_HEARTBEAT_SECONDS", "30")
        monkeypatch.setenv("STREAM_MAX_SECONDS", "0.4")
        upstream = SlowUpstream(seconds=30.0)
        mock_services.router.route = upstream.route

        with caplog.at_level("WARNING"):
            sent, elapsed = _run_asgi_stream(
                mock_services, {"question": "hi", "session_id": "deadline"}, timeout=6.0
            )

        # The application, not Cloud Run, ended the stream — and it was quick.
        assert upstream.cancelled.is_set(), (
            "the deadline must cancel the in-flight upstream work"
        )
        assert not upstream.completed
        assert 0.3 <= elapsed < 3.0, f"deadline of 0.4s took {elapsed:.2f}s to fire"

        # The stream ended normally at the ASGI level: response start, frames, clean end.
        types = [m["type"] for m in sent]
        assert types[0] == "http.response.start"
        assert sent[0]["status"] == 200
        assert types[-1] == "http.response.body"
        assert sent[-1]["more_body"] is False, (
            "stream must end with a normal end-of-response"
        )

        events = _data_events(_body_bytes(sent))
        assert events, "the client must be told something"
        assert events[-1]["type"] == "done"
        assert "deadline" in events[-1]["content"]
        assert "3600" in events[-1]["content"]
        # No truncated frame and no error event: the client sees exactly one terminal done.
        assert all(e["type"] != "error" for e in events)
        assert sum(1 for e in events if e["type"] == "done") == 1
        assert _body_bytes(sent).endswith(b"\r\n\r\n"), "last frame must be complete"

        # Accounting says the deadline, not an abort and not an error.
        snapshot = stream_connections.snapshot()
        assert snapshot["active"] == 0
        assert snapshot["recent"][-1]["reason"] == REASON_DEADLINE
        assert "stream.deadline.reached" in caplog.text

    def test_deadline_is_honoured_even_when_configured_above_the_ceiling(
        self, client, mock_services, monkeypatch
    ):
        """Configured at 10 s, scaled here: the clamp guarantees < 3600 s at any setting."""
        monkeypatch.setenv("STREAM_MAX_SECONDS", "7200")
        mock_services.router.route = AsyncMock(
            return_value=(_intent_result(), _handler_result(answer="fine"))
        )
        resp = client.post("/api/chat/query", json={"question": "hi"})
        assert resp.status_code == 200
        assert max_stream_seconds() == 3599.0
        assert _data_events(resp.content)[-1]["type"] == "done"

    def test_deadline_does_not_fire_for_a_stream_inside_its_budget(
        self, client, mock_services, monkeypatch
    ):
        monkeypatch.setenv("STREAM_MAX_SECONDS", "30")
        mock_services.router.route = AsyncMock(
            return_value=(_intent_result(), _handler_result(answer="quick answer"))
        )
        resp = client.post("/api/chat/query", json={"question": "hi"})
        events = _data_events(resp.content)
        assert [e["type"] for e in events] == ["intent", "text", "done"]
        assert events[-1].get("content", "") == ""
        assert stream_connections.snapshot()["recent"][-1]["reason"] == "complete"
