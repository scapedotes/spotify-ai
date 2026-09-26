"""Tests for the updated SSE route handler."""

from spotify_ai.ai.routes import _sse_event


class TestSSEEventHelper:
    """Verify the SSE event builder handles new event types."""

    def test_intent_event(self):
        event = _sse_event("intent", "query_db")
        import json

        data = json.loads(event["data"])
        assert data["type"] == "intent"
        assert data["content"] == "query_db"

    def test_tool_call_event(self):
        event = _sse_event("tool_call", '[{"tool": "search"}]')
        import json

        data = json.loads(event["data"])
        assert data["type"] == "tool_call"

    def test_memory_event(self):
        event = _sse_event("memory", '{"action": "stored"}')
        import json

        data = json.loads(event["data"])
        assert data["type"] == "memory"

    def test_sql_event(self):
        """Existing sql event still works."""
        event = _sse_event("sql", "SELECT 1")
        import json

        data = json.loads(event["data"])
        assert data["type"] == "sql"
        assert data["content"] == "SELECT 1"

    def test_text_event(self):
        """Existing text event still works."""
        event = _sse_event("text", "Hello")
        import json

        data = json.loads(event["data"])
        assert data["type"] == "text"
        assert data["content"] == "Hello"

    def test_done_event(self):
        """Existing done event still works."""
        event = _sse_event("done")
        import json

        data = json.loads(event["data"])
        assert data["type"] == "done"
        assert "content" not in data


class TestRouterIntegration:
    """Verify the route handler uses the Router."""

    def test_create_chat_services_wires_router(self):
        """create_chat_services() returns a ChatServices with a router."""
        from unittest.mock import patch

        from spotify_ai.ai.routes import create_chat_services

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
            services = create_chat_services()
        assert services.router is not None
