"""Roadmap v6 Phase 3: active Hindsight learning loop tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from spotify_ai.ai import routes as ai_routes
from spotify_ai.api import learning_routes
from spotify_ai.db import models
from spotify_ai.services import liked_sync, prompt_feedback

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "spotify_ai" / "web" / "static"
TEMPLATES = ROOT / "src" / "spotify_ai" / "web" / "templates"


def test_schema_first_class_memory_flags_and_persistent_feedback() -> None:
    assert hasattr(models.ConversationMemory, "pinned_at")
    assert hasattr(models.ConversationMemory, "retired_at")
    assert models.PromptFeedback.__tablename__ == "prompt_feedback"
    assert models.LearningDirective.__tablename__ == "learning_directive"
    migration = (ROOT / "migrations" / "026_roadmap_v6.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS pinned_at" in migration
    assert "ADD COLUMN IF NOT EXISTS retired_at" in migration
    assert "prompt_feedback" in migration
    assert "learning_directive" in migration


def test_frontend_wires_feedback_memory_graph_and_learning_ux() -> None:
    chat_js = (STATIC / "chat.js").read_text(encoding="utf-8")
    graph_js = (STATIC / "js" / "hindsight-graph.js").read_text(encoding="utf-8")
    settings = (TEMPLATES / "settings.html").read_text(encoding="utf-8")
    insights = (TEMPLATES / "insights.html").read_text(encoding="utf-8")
    settings_js = (STATIC / "js" / "settings.js").read_text(encoding="utf-8")

    assert "/api/chat/suggestions/feedback" in chat_js
    assert 'sendSuggestionFeedback("dismiss"' in chat_js
    assert "data-suggestion-dismiss" in chat_js
    assert "u2726 Learned" in chat_js
    assert 'data-chat-role", "learned-chip"' in chat_js
    assert "/api/memory/graph" in graph_js
    assert "/api/memory?limit=200" not in graph_js
    assert 'id="learning"' in settings
    assert 'id="mcp"' in settings
    assert 'id="security"' in settings
    assert "data-learning-directives" in settings
    assert "/api/learning/directives" in settings_js
    assert "/api/mcp/servers" in settings_js
    assert 'data-testid="insights-learned"' in insights
    assert "Explore in Chat" in insights
    assert "Turn into Playlist" in insights


def test_learning_api_routes_registered() -> None:
    paths = {route.path for route in learning_routes.router.routes}
    assert "/api/learning/directives" in paths
    assert "/api/learning/directives/{directive_id}" in paths
    assert "/api/learning/signals" in paths
    assert "/api/learning/narrative" in paths


@pytest.mark.asyncio
async def test_suggestion_feedback_persists(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded = AsyncMock(return_value=True)
    monkeypatch.setattr(prompt_feedback, "record_feedback", recorded)
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(db_available=False)),
        client=SimpleNamespace(host="127.0.0.1"),
        headers={},
        cookies={},
    )
    body = ai_routes.PromptFeedbackRequest(
        action="dismiss", label="Late night", query="Play late-night jazz", kind="music"
    )
    result = await ai_routes.suggestion_feedback(body, request)
    assert result["ok"] is True
    assert result["action"] == "dismiss"
    recorded.assert_awaited_once()


def test_liked_diff_poller_default_interval_and_manual_endpoint() -> None:
    assert liked_sync.LIKED_POLL_INTERVAL_S == 15 * 60
    assert liked_sync.LIKED_TOP_LIMIT == 50
    paths = {
        route.path
        for route in __import__(
            "spotify_ai.api.player_api", fromlist=["router"]
        ).router.routes
    }
    assert "/api/spotify/player/sync-liked" in paths
    assert liked_sync._spotify_id_from_uri("spotify:track:abc") == "abc"
    liked_template = (TEMPLATES / "liked.html").read_text(encoding="utf-8")
    assert "data-sync-liked" in liked_template
