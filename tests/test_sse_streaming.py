"""Tests for the SSE streaming endpoint (POST /api/chat/query).

Verifies the full SSE event lifecycle: intent, tool_call, sql, memory,
text, done, and error event types.  Uses mocked LLM/session dependencies
so no real network calls are made.
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_services():
    """Build a ChatServices with all dependencies mocked."""
    with (
        patch("spotify_ai.ai.routes.LLMClient"),
        patch("spotify_ai.ai.routes.EmbeddingService"),
        patch("spotify_ai.ai.routes.MemoryStore"),
        patch("spotify_ai.ai.routes.MemoryExtractor"),
        patch("spotify_ai.ai.routes.MemoryInjector"),
        patch("spotify_ai.ai.routes.NaturalLanguageQueryEngine"),
        patch("spotify_ai.ai.routes.HybridRecommender"),
        patch("spotify_ai.ai.routes.Router"),
    ):
        from spotify_ai.ai.routes import create_chat_services

        services = create_chat_services()

        # Wire the router mock so route() returns predictable results
        services.router = MagicMock()
        services.router.route = AsyncMock()
        services.router.generate_response = AsyncMock()
        services.router.post_process = None

        services.memory_injector = MagicMock()
        services.memory_injector.inject = AsyncMock(return_value=[])
        services.memory_extractor = MagicMock()
        services.memory_extractor.extract = AsyncMock()

        yield services


@pytest.fixture
def client(mock_services):
    """FastAPI TestClient with mocked chat services attached."""
    from spotify_ai.api.main import create_app

    app = create_app()
    app.state.chat_services = mock_services
    return TestClient(app)


# ---------------------------------------------------------------------------
# SSE event builders (unit tests)
# ---------------------------------------------------------------------------


class TestSSEEventUnit:
    """Direct unit tests for the _sse_event helper."""

    def test_sse_event_text(self):
        from spotify_ai.ai.routes import _sse_event

        event = _sse_event("text", "Hello world")
        payload = json.loads(event["data"])
        assert payload["type"] == "text"
        assert payload["content"] == "Hello world"

    def test_sse_event_done(self):
        from spotify_ai.ai.routes import _sse_event

        event = _sse_event("done")
        payload = json.loads(event["data"])
        assert payload["type"] == "done"
        assert "content" not in payload

    def test_sse_event_sql(self):
        from spotify_ai.ai.routes import _sse_event

        event = _sse_event("sql", "SELECT 1")
        payload = json.loads(event["data"])
        assert payload["type"] == "sql"
        assert payload["content"] == "SELECT 1"

    def test_sse_event_tool_call(self):
        from spotify_ai.ai.routes import _sse_event

        event = _sse_event("tool_call", '[{"tool": "search"}]')
        payload = json.loads(event["data"])
        assert payload["type"] == "tool_call"

    def test_sse_event_memory(self):
        from spotify_ai.ai.routes import _sse_event

        event = _sse_event("memory", '{"action": "stored"}')
        payload = json.loads(event["data"])
        assert payload["type"] == "memory"

    def test_sse_event_intent(self):
        from spotify_ai.ai.routes import _sse_event

        event = _sse_event("intent", "query_db")
        payload = json.loads(event["data"])
        assert payload["type"] == "intent"
        assert payload["content"] == "query_db"

    def test_sse_event_error(self):
        from spotify_ai.ai.routes import _sse_event

        event = _sse_event("error", "Something broke")
        payload = json.loads(event["data"])
        assert payload["type"] == "error"
        assert "Something broke" in payload["content"]


# ---------------------------------------------------------------------------
# Integration-style SSE stream tests
# ---------------------------------------------------------------------------


class TestSSEStreamIntegration:
    """Test the full SSE stream via TestClient with mocked internals."""

    def _make_handler_result(self, intent="query_db", sql=None, answer=None):
        """Create a minimal HandlerResult for testing."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        return HandlerResult(
            intent=Intent(intent)
            if hasattr(Intent, intent.upper())
            else Intent.QUERY_DB,
            context={"result": "mocked"},
            sql=sql,
            answer=answer,
            tool_calls=[{"tool": "search", "args": {"q": "test"}}] if sql else None,
            memory_entries=[{"key": "test_mem", "content": "test"}] if sql else None,
        )

    def _make_intent_result(self, intent="query_db"):
        from spotify_ai.ai.handlers import Intent, IntentResult

        return IntentResult(
            intent=Intent(intent)
            if hasattr(Intent, intent.upper())
            else Intent.QUERY_DB,
            confidence=0.95,
            params={"question": "test"},
        )

    def test_stream_emits_all_event_types(self, client, mock_services):
        """SSE stream emits intent, sql, tool_call, memory, text, and done events."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        handler_result = HandlerResult(
            intent=Intent.QUERY_DB,
            context={"result": "mocked"},
            sql="SELECT * FROM tracks LIMIT 5",
            answer="Here are your top tracks.",
            tool_calls=[{"tool": "search", "args": {"q": "test"}}],
            memory_entries=[{"key": "test_mem", "content": "test"}],
        )
        intent_result = self._make_intent_result("query_db")
        mock_services.router.route = AsyncMock(
            return_value=(intent_result, handler_result)
        )

        resp = client.post(
            "/api/chat/query",
            json={"question": "top tracks", "show_sql": True},
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "text/event-stream; charset=utf-8"

        # Parse all SSE events from the response
        events = []
        for line in resp.text.strip().split("\n\n"):
            for part in line.split("\n"):
                if part.startswith("data: "):
                    payload = json.loads(part[6:])
                    events.append(payload)

        event_types = {e["type"] for e in events}
        assert "intent" in event_types
        assert "sql" in event_types
        assert "tool_call" in event_types
        assert "memory" in event_types
        assert "text" in event_types
        assert "done" in event_types

    def _event_payloads(self, resp):
        payloads = []
        for line in resp.text.strip().split("\n\n"):
            for part in line.split("\n"):
                if part.startswith("data: "):
                    payloads.append(json.loads(part[6:]))
        return payloads

    @pytest.mark.parametrize("legacy_streaming", [None, True, False])
    def test_endpoint_always_streams_sse(self, client, mock_services, legacy_streaming):
        """The API is always SSE; the removed UI toggle never gated it."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "mocked"},
                    answer="Streamed answer.",
                ),
            )
        )
        body = {"question": "hello", "show_sql": False}
        if legacy_streaming is not None:
            body["streaming"] = legacy_streaming
        resp = client.post("/api/chat/query", json=body)
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "text/event-stream; charset=utf-8"
        events = self._event_payloads(resp)
        assert any(
            e["type"] == "text" and "Streamed answer." in e["content"] for e in events
        )
        assert events[-1]["type"] == "done"

    def test_show_sql_without_sql_emits_explicit_notice(self, client, mock_services):
        """show_sql=true with no SQL states that clearly instead of staying silent."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("recommend"),
                HandlerResult(
                    intent=Intent.RECOMMEND,
                    context={"tracks": []},
                    answer="Here are recommendations.",
                    sql=None,
                ),
            )
        )
        resp = client.post(
            "/api/chat/query",
            json={"question": "recommend something", "show_sql": True},
        )
        assert resp.status_code == 200
        events = self._event_payloads(resp)
        types = [e["type"] for e in events]
        assert "sql" not in types
        notices = [e for e in events if e["type"] == "sql_none"]
        assert len(notices) == 1
        assert "did not produce SQL" in notices[0]["content"]

    def test_hidden_sql_is_not_emitted_or_leaked(self, client, mock_services):
        """show_sql=false emits no SQL event, no notice, and no SQL text."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        secret_sql = "SELECT * FROM tracks WHERE 1=1"
        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "mocked"},
                    sql=secret_sql,
                    answer="Results.",
                ),
            )
        )
        resp = client.post(
            "/api/chat/query",
            json={"question": "my tracks", "show_sql": False},
        )
        assert resp.status_code == 200
        events = self._event_payloads(resp)
        types = [e["type"] for e in events]
        assert "sql" not in types
        assert "sql_none" not in types
        assert secret_sql not in resp.text

    def test_hidden_sql_is_redacted_from_tool_call_params(self, client, mock_services):
        """show_sql=false redacts SQL-bearing tool_call params too."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        secret_sql = "SELECT secret FROM tracks WHERE 1=1"
        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "mocked"},
                    sql=secret_sql,
                    answer="Results.",
                    tool_calls=[
                        {
                            "tool": "query_database_sql",
                            "params": {"sql": secret_sql},
                        }
                    ],
                ),
            )
        )
        hidden = client.post(
            "/api/chat/query",
            json={"question": "my tracks", "show_sql": False},
        )
        assert hidden.status_code == 200
        hidden_events = self._event_payloads(hidden)
        tool_call = next(e for e in hidden_events if e["type"] == "tool_call")
        assert secret_sql not in tool_call["content"]
        assert "[redacted]" in tool_call["content"]

        shown = client.post(
            "/api/chat/query",
            json={"question": "my tracks", "show_sql": True},
        )
        assert shown.status_code == 200
        shown_events = self._event_payloads(shown)
        shown_tool_call = next(e for e in shown_events if e["type"] == "tool_call")
        assert secret_sql in shown_tool_call["content"]

    def test_agent_propagates_executed_sql_to_handler_result(self, monkeypatch):
        """The tool-calling path surfaces the SQL that ran to the SSE layer."""
        from spotify_ai.ai.abstract.interfaces import LLMResponse, ToolCall
        from spotify_ai.ai.agent import ToolCallingAgent
        from spotify_ai.ai.handlers import HandlerResult, Intent

        class _LLM:
            supports_tool_calling = True

            def __init__(self):
                self._responses = [
                    LLMResponse(
                        text="",
                        tool_calls=[
                            ToolCall(
                                id="c1",
                                name="query_extended_history",
                                input={"sql_question": "how many plays"},
                            )
                        ],
                    ),
                    LLMResponse(text="You have 42 plays.", tool_calls=[]),
                ]

            async def invoke_with_tools(self, *args, **kwargs):
                return self._responses.pop(0)

            async def invoke(self, *args, **kwargs):
                return "You have 42 plays."

        fake_handler = MagicMock()
        fake_handler.execute = AsyncMock(
            return_value=HandlerResult(
                intent=Intent.QUERY_DB,
                context={"rows": [{"total": 42}]},
                sql="SELECT COUNT(*) AS total FROM tracks",
                answer="You have 42 plays.",
            )
        )
        monkeypatch.setattr(
            "spotify_ai.ai.agent.SQLQueryHandler", MagicMock(return_value=fake_handler)
        )
        intent, result = asyncio.run(
            ToolCallingAgent(_LLM()).run("how many plays", session_id="s1")
        )
        assert intent == Intent.QUERY_DB
        assert result.sql == "SELECT COUNT(*) AS total FROM tracks"

    def test_stream_without_sql_omits_sql_events(self, client, mock_services):
        """When show_sql=False the sql event is not emitted."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "mocked"},
                    sql="SELECT * FROM tracks",
                    answer="Results.",
                ),
            )
        )

        resp = client.post(
            "/api/chat/query",
            json={"question": "my tracks", "show_sql": False},
        )
        assert resp.status_code == 200

        event_types = set()
        for line in resp.text.strip().split("\n\n"):
            for part in line.split("\n"):
                if part.startswith("data: "):
                    payload = json.loads(part[6:])
                    event_types.add(payload["type"])

        assert "intent" in event_types
        assert "sql" not in event_types
        assert "text" in event_types
        assert "done" in event_types

    def test_stream_error_handling(self, client, mock_services):
        """When route() raises an exception, an error event is emitted."""
        mock_services.router.route = AsyncMock(
            side_effect=RuntimeError("LLM unavailable")
        )

        resp = client.post(
            "/api/chat/query",
            json={"question": "top tracks"},
        )
        assert resp.status_code == 200

        events = []
        for line in resp.text.strip().split("\n\n"):
            for part in line.split("\n"):
                if part.startswith("data: "):
                    payload = json.loads(part[6:])
                    events.append(payload)

        error_events = [e for e in events if e["type"] == "error"]
        assert len(error_events) == 1
        # The frame is a typed, human sentence and never echoes the exception
        # string (it can carry a DSN or a provider key).
        assert "internal error" in error_events[0]["content"].lower()
        assert "LLM unavailable" not in error_events[0]["content"]

        done_events = [e for e in events if e["type"] == "done"]
        assert len(done_events) == 1

    def test_stream_order_is_correct(self, client, mock_services):
        """Events appear in the expected order: intent → tool_call → sql → memory → text → done."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "data"},
                    sql="SELECT 1",
                    answer="Response text.",
                    tool_calls=[{"tool": "search"}],
                    memory_entries=[{"key": "mem"}],
                ),
            )
        )

        resp = client.post(
            "/api/chat/query",
            json={"question": "test", "show_sql": True},
        )
        assert resp.status_code == 200

        types = []
        for line in resp.text.strip().split("\n\n"):
            for part in line.split("\n"):
                if part.startswith("data: "):
                    payload = json.loads(part[6:])
                    types.append(payload["type"])

        # The full expected sequence
        expected_order = ["intent", "tool_call", "sql", "memory", "text", "done"]
        # Check that the relevant event types appear in the right relative order
        filtered = [t for t in types if t in expected_order]
        assert filtered == expected_order

    def test_stream_handles_empty_question(self, client):
        """A question with min_length=1 should reject empty string."""
        resp = client.post(
            "/api/chat/query",
            json={"question": "", "show_sql": False},
        )
        assert resp.status_code == 422  # Validation error

    def test_stream_uses_session_id(self, client, mock_services):
        """Session ID is passed through to memory injector and router."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "data"},
                    answer="test",
                ),
            )
        )

        resp = client.post(
            "/api/chat/query",
            json={"question": "my top artists", "session_id": "test-session-42"},
        )
        assert resp.status_code == 200

        # Verify session ID was passed to inject and route
        args, kwargs = mock_services.memory_injector.inject.await_args
        assert args[0] == "test-session-42"

        _, kwargs = mock_services.router.route.await_args
        assert kwargs.get("session_id") == "test-session-42"

    def test_stream_with_default_session_id(self, client, mock_services):
        """When no session_id provided, default 'default' is used."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "data"},
                    answer="test",
                ),
            )
        )

        resp = client.post(
            "/api/chat/query",
            json={"question": "my top artists"},
        )
        assert resp.status_code == 200

        args, kwargs = mock_services.memory_injector.inject.await_args
        assert args[0] == "default"

    def test_stream_memory_injector_called(self, client, mock_services):
        """Memory injector is called before routing."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "data"},
                    answer="test",
                ),
            )
        )
        mock_services.memory_injector.inject = AsyncMock(return_value=[])

        resp = client.post(
            "/api/chat/query",
            json={"question": "top genres"},
        )
        assert resp.status_code == 200
        mock_services.memory_injector.inject.assert_awaited_once()

    def test_stream_memory_extractor_called(self, client, mock_services):
        """Memory extractor is called after response."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "data"},
                    answer="test",
                ),
            )
        )
        mock_services.memory_extractor.extract = AsyncMock()

        resp = client.post(
            "/api/chat/query",
            json={"question": "top genres"},
        )
        assert resp.status_code == 200
        mock_services.memory_extractor.extract.assert_awaited_once()

    def test_stream_survives_a_failing_memory_write_back(self, client, mock_services):
        """F-9: extraction failures never break a chat turn.

        A memory write-back that explodes on the background rail is decoration
        lost, not a turn lost: the owner still gets the full answer, the done
        event, and no error event.
        """
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "data"},
                    answer="Here are your top tracks.",
                ),
            )
        )
        mock_services.memory_extractor.extract = AsyncMock(
            side_effect=RuntimeError("the memory store is unreachable")
        )

        resp = client.post("/api/chat/query", json={"question": "top genres"})

        assert resp.status_code == 200
        assert "Here are your top tracks." in resp.text
        assert '"type": "done"' in resp.text
        assert '"type": "error"' not in resp.text
        mock_services.memory_extractor.extract.assert_awaited_once()

    def test_stream_recommend_endpoint(self, client):
        """POST /api/chat/recommend exists and returns 500 with no services."""
        resp = client.post(
            "/api/chat/recommend",
            json={"track_uri": "spotify:track:abc123", "top_n": 10},
        )
        # Chat services are mocked via fixture but recommend is not affected
        assert resp.status_code in (200, 500)

    def test_chat_history_endpoint(self, client):
        """GET /api/chat/history returns 200 with chat services."""
        resp = client.get("/api/chat/history?session_id=default&limit=5")
        assert resp.status_code == 200

    def test_chat_history_validation(self, client):
        """GET /api/chat/history rejects invalid limit."""
        resp = client.get("/api/chat/history?limit=0")
        assert resp.status_code == 422

        resp = client.get("/api/chat/history?limit=101")
        assert resp.status_code == 422

    def test_stream_response_with_show_sql_defaults(self, client, mock_services):
        """show_sql defaults to False."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "mocked"},
                    sql="SELECT * FROM tracks",
                    answer="Results.",
                ),
            )
        )

        resp = client.post(
            "/api/chat/query",
            json={"question": "my tracks"},
        )
        assert resp.status_code == 200

        event_types = set()
        for line in resp.text.strip().split("\n\n"):
            for part in line.split("\n"):
                if part.startswith("data: "):
                    payload = json.loads(part[6:])
                    event_types.add(payload["type"])

        assert "sql" not in event_types

    def test_hidden_sql_redacts_tool_call_parameters(self, client, mock_services):
        """show_sql=false must not serialize SQL-bearing tool parameters."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "mocked"},
                    sql="SELECT secret_column FROM private_table",
                    answer="Results.",
                    tool_calls=[
                        {
                            "tool": "query_database_sql",
                            "params": {
                                "sql": "SELECT secret_column FROM private_table"
                            },
                        }
                    ],
                ),
            )
        )

        resp = client.post(
            "/api/chat/query",
            json={"question": "my tracks", "show_sql": False},
        )
        assert resp.status_code == 200

        tool_payload = None
        for line in resp.text.strip().split("\n\n"):
            for part in line.split("\n"):
                if part.startswith("data: "):
                    payload = json.loads(part[6:])
                    if payload["type"] == "tool_call":
                        tool_payload = json.loads(payload["content"])

        assert tool_payload == [
            {"tool": "query_database_sql", "params": {"sql": "[redacted]"}}
        ]

    def test_stream_preserves_answer_from_handler(self, client, mock_services):
        """When handler_result.answer is set, it's used directly without LLM call."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "mocked"},
                    answer="Direct answer from handler",
                ),
            )
        )

        resp = client.post(
            "/api/chat/query",
            json={"question": "my tracks"},
        )
        assert resp.status_code == 200

        text_events = []
        for line in resp.text.strip().split("\n\n"):
            for part in line.split("\n"):
                if part.startswith("data: "):
                    payload = json.loads(part[6:])
                    if payload["type"] == "text":
                        text_events.append(payload["content"])

        assert any("Direct answer from handler" in t for t in text_events)

    def test_stream_db_timeout_emits_error(self, client, mock_services):
        """When database query stalls > 15s or raises DatabaseTimeoutError,
        emit event: error with {"error": "Database timeout / service degraded"}
        and terminate stream cleanly."""
        from spotify_ai.ai.routes import DatabaseTimeoutError

        mock_services.router.route = AsyncMock(
            side_effect=DatabaseTimeoutError("Database timeout / service degraded")
        )

        resp = client.post(
            "/api/chat/query",
            json={"question": "top tracks"},
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "text/event-stream; charset=utf-8"

        # Check raw SSE frame — a typed sentence, never the raw exception text.
        assert '"type": "error"' in resp.text
        assert "Your listening database is temporarily unavailable." in resp.text
        assert "service degraded" not in resp.text

        # Verify clean termination (no done or text events emitted after error)
        assert '"type": "done"' not in resp.text
        assert '"type": "text"' not in resp.text

    def test_stream_db_unavailable_emits_error(self, client, mock_services):
        """When database is offline or unreachable (OperationalError / DatabaseUnavailableError),
        emit event: error with {"error": "Database timeout / service degraded"} and terminate cleanly."""
        from sqlalchemy.exc import OperationalError

        mock_services.router.route = AsyncMock(
            side_effect=OperationalError(
                "could not connect to server", params=None, orig=Exception()
            )
        )

        resp = client.post(
            "/api/chat/query",
            json={"question": "top tracks"},
        )
        assert resp.status_code == 200
        assert '"type": "error"' in resp.text
        assert "Your listening database is temporarily unavailable." in resp.text
        assert "could not connect to server" not in resp.text
        assert '"type": "done"' not in resp.text

    def test_get_chat_stream_endpoint(self, client, mock_services):
        """GET /api/chat/stream streams events for browser EventSource compatibility."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "data"},
                    answer="Results from GET stream.",
                ),
            )
        )

        resp = client.get("/api/chat/stream?question=my+top+artists")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "text/event-stream; charset=utf-8"
        assert "Results from GET stream." in resp.text
        assert '"type": "done"' in resp.text

    def test_post_chat_stream_endpoint(self, client, mock_services):
        """POST /api/chat/stream behaves as an alias for POST /api/chat/query."""
        from spotify_ai.ai.handlers import HandlerResult, Intent

        mock_services.router.route = AsyncMock(
            return_value=(
                self._make_intent_result("query_db"),
                HandlerResult(
                    intent=Intent.QUERY_DB,
                    context={"result": "data"},
                    answer="Results from POST stream.",
                ),
            )
        )

        resp = client.post("/api/chat/stream", json={"question": "my top artists"})
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "text/event-stream; charset=utf-8"
        assert "Results from POST stream." in resp.text
