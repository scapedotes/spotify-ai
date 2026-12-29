"""Regression and contract tests for the Hindsight, Dynamic Suggestions & UI upgrade."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

from spotify_ai.ai.chat_preferences import (
    DEFAULT_PREFERENCES,
    normalize_preferences,
    preference_prompt,
)
from spotify_ai.ai.memory.hindsight import (
    _session_matches,
    reset_hindsight_memory_scope,
    set_hindsight_memory_scope,
)
from spotify_ai.ai.routes import SuggestionFacts, _generate_llm_suggestions
from spotify_ai.api.ui_routes import MemoryListResponse

_WEB_ROOT = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"


def test_hindsight_session_matches_prevents_false_mismatch() -> None:
    """Owner threads recall global, shared, and cross-thread owner memories by default."""
    assert _session_matches("global", "owner-abc123", "all") is True
    assert _session_matches("default", "owner-abc123", "all") is True
    assert _session_matches("learning", "owner-abc123", "all") is True
    assert _session_matches("owner-old999", "owner-abc123", "all") is True
    assert _session_matches(None, "owner-abc123", "all") is True
    # Unrelated non-owner test sessions remain isolated.
    assert _session_matches("s2", "s1", "all") is False


def test_hindsight_session_matches_respects_memory_scope() -> None:
    """Thread scope enforces strict single-thread isolation; global allows shared."""
    tok_thread = set_hindsight_memory_scope("thread")
    try:
        assert _session_matches("owner-abc123", "owner-abc123") is True
        assert _session_matches("global", "owner-abc123") is False
        assert _session_matches("owner-old999", "owner-abc123") is False
    finally:
        reset_hindsight_memory_scope(tok_thread)

    tok_global = set_hindsight_memory_scope("global")
    try:
        assert _session_matches("global", "owner-abc123") is True
        assert _session_matches("owner-old999", "owner-abc123") is False
    finally:
        reset_hindsight_memory_scope(tok_global)


def test_chat_preferences_hindsight_scope_and_disposition() -> None:
    """New Hindsight preferences normalize safely and shape the system prompt."""
    assert DEFAULT_PREFERENCES["memory_scope"] == "all"
    assert DEFAULT_PREFERENCES["hindsight_disposition"] == "balanced"

    prefs = normalize_preferences(
        {"memory_scope": "thread", "hindsight_disposition": "analytical"}
    )
    assert prefs["memory_scope"] == "thread"
    assert prefs["hindsight_disposition"] == "analytical"
    prompt = preference_prompt(prefs)
    assert "analytical" in prompt.lower()

    exploratory = normalize_preferences({"hindsight_disposition": "exploratory"})
    assert "exploratory" in preference_prompt(exploratory).lower()

    clamped = normalize_preferences(
        {"memory_scope": "invalid", "hindsight_disposition": "wild"}
    )
    assert clamped["memory_scope"] == "all"
    assert clamped["hindsight_disposition"] == "balanced"


def test_generate_llm_suggestions_preserves_taxonomy_and_deduplicates_asked() -> None:
    """LLM suggestions keep 4-way taxonomy kinds and skip already-asked questions."""
    llm = AsyncMock()
    llm.invoke.return_value = json.dumps(
        [
            {
                "label": "Already asked",
                "query": "What are my top artists?",
                "kind": "followup",
                "why": "duplicate should be dropped",
            },
            {
                "label": "Dig into Metric",
                "query": "When did my Metric plays spike most?",
                "kind": "followup",
                "why": "deepens Turn 1",
            },
            {
                "label": "Late-night memory",
                "query": "Does my late-night rock pattern hold this month?",
                "kind": "memory",
                "why": "connects Hindsight observation",
            },
            {
                "label": "Weekend shift",
                "query": "Compare my Friday night vs Sunday morning energy",
                "kind": "insight",
                "why": "real listening anomaly",
            },
            {
                "label": "Build crossover mix",
                "query": "Build a 12-track playlist bridging Metric and Deftones",
                "kind": "explore",
                "why": "actionable discovery",
            },
        ]
    )
    facts = SuggestionFacts(
        plays=14200,
        top_artists=[{"name": "Metric", "plays": 412}],
        memories=[
            {"text": "User loves late-night alternative rock", "type": "observation"}
        ],
        recent_messages=[
            {"role": "user", "content": "What are my top artists?"},
            {
                "role": "assistant",
                "content": "Your top artist is Metric with 412 plays.",
            },
        ],
        last_message="What are my top artists?",
        turn_count=1,
    )

    result = asyncio.run(_generate_llm_suggestions(llm, facts, limit=4))
    assert result is not None
    assert len(result) == 4
    queries = [chip["query"] for chip in result]
    assert "What are my top artists?" not in queries
    kinds = {chip["kind"] for chip in result}
    assert kinds == {"followup", "memory", "insight", "explore"}
    assert all(chip.get("source") == "llm" for chip in result)


def test_memory_list_response_includes_full_table_stats_fields() -> None:
    """MemoryListResponse exposes optional category_counts and confidence_buckets."""
    resp = MemoryListResponse(
        memories=[],
        total=441,
        retired=12,
        category_counts={"observation": 81, "insight": 124, "preference": 236},
        confidence_buckets={"high": 320, "medium": 100, "low": 21},
    )
    assert resp.total == 441
    assert sum(resp.category_counts.values()) == 441
    assert sum(resp.confidence_buckets.values()) == 441


def test_frontend_live_audit_fixes_in_place() -> None:
    """Verify key DOM, event, and CSS fixes discovered during the live audit."""
    chat_js = (_WEB_ROOT / "static" / "chat.js").read_text(encoding="utf-8")
    assert '[data-chat-msg-role="assistant"]' in chat_js
    assert '[data-chat-role="msg-content"]' in chat_js
    assert "toolStep.open = false;" in chat_js
    assert 'CustomEvent("spotify:memory-recalled"' in chat_js
    assert 'recordVerbose("sql_none"' in chat_js
    assert "shouldRefreshFollowups" in chat_js

    graph_js = (_WEB_ROOT / "static" / "js" / "hindsight-graph.js").read_text(
        encoding="utf-8"
    )
    assert "m.memory_type || m.category || m.type" in graph_js

    chat_page_js = (_WEB_ROOT / "static" / "js" / "chat-page.js").read_text(
        encoding="utf-8"
    )
    assert "include_stats=1" in chat_page_js
    assert "savedChatScrollTop" in chat_page_js
    assert 'addEventListener("spotify:memory-recalled"' in chat_page_js
    assert "st.reachable" in chat_page_js
    assert "memory-reflect-now" in chat_page_js
    assert "memory-settings-reset" in chat_page_js

    chat_sheet_js = (_WEB_ROOT / "static" / "js" / "chat-sheet.js").read_text(
        encoding="utf-8"
    )
    assert "spotify_chat_stashed_draft" in chat_sheet_js
    assert "[data-chat-explore]" in chat_sheet_js

    chat_html = (_WEB_ROOT / "templates" / "chat.html").read_text(encoding="utf-8")
    assert 'data-memory-setting="memory_scope"' in chat_html
    assert 'data-memory-setting="hindsight_disposition"' in chat_html
    assert 'data-chat-role="memory-reflect-now"' in chat_html
    assert 'data-chat-role="memory-settings-reset"' in chat_html

    chat_v6_css = (_WEB_ROOT / "static" / "css" / "chat-v6.css").read_text(
        encoding="utf-8"
    )
    assert "top: var(--chat-topbar-h, 54px);" in chat_v6_css
    assert ".chat-inline-followup-kind" in chat_v6_css

    v6_css = (_WEB_ROOT / "static" / "css" / "v6.css").read_text(encoding="utf-8")
    assert "padding-bottom: calc(var(--tabbar-height, 64px) + 84px);" in v6_css
