"""Tests for Living Conversational Chat Suggestions & Post-Deploy Live Bug Fixes."""

from pathlib import Path

from spotify_ai.ai.routes import (
    SuggestionFacts,
    _build_conversational_and_hindsight_chips,
    _extract_conversation_entities,
    build_suggestions,
)
from spotify_ai.api.learning_routes import router as learning_router

ROOT = Path(__file__).resolve().parent.parent
CHAT_JS = ROOT / "src" / "spotify_ai" / "web" / "static" / "chat.js"
CHAT_PAGE_JS = ROOT / "src" / "spotify_ai" / "web" / "static" / "js" / "chat-page.js"
CHAT_V6_CSS = ROOT / "src" / "spotify_ai" / "web" / "static" / "css" / "chat-v6.css"
V6_CSS = ROOT / "src" / "spotify_ai" / "web" / "static" / "css" / "v6.css"
INSIGHTS_HTML = ROOT / "src" / "spotify_ai" / "web" / "templates" / "insights.html"


def test_extract_conversation_entities_reads_quoted_and_bolded_items() -> None:
    reply = (
        'You should try **"Midnight City"** by **M83** or "Lovesong" by **The Cure**.'
    )
    entities = _extract_conversation_entities(reply)
    assert "Midnight City" in entities
    assert "Lovesong" in entities


def test_conversational_and_hindsight_chips_evolve_and_rotate_on_nonce() -> None:
    facts = SuggestionFacts(
        top_artists=[
            {"name": "Metric", "plays": 25},
            {"name": "The Cure", "plays": 19},
            {"name": "Khruangbin", "plays": 12},
        ],
        top_tracks=[
            {"name": "Black Sheep", "artist": "Metric", "plays": 10},
            {"name": "Lovesong", "artist": "The Cure", "plays": 8},
        ],
        memories=[
            {
                "text": "User loves melancholic 80s synth-pop and post-punk at night.",
                "type": "preference",
            },
        ],
        last_message="Tell me about Metric",
        recent_messages=[
            {"role": "user", "content": "Tell me about Metric"},
            {
                "role": "assistant",
                "content": 'Your top recent track is **"Black Sheep"** by **Metric**, alongside **"Lovesong"** by **The Cure**.',
            },
        ],
        turn_count=2,
    )
    chips_a = build_suggestions(facts, surface="context", limit=4, offset=0, nonce=0)
    chips_b = build_suggestions(
        facts,
        surface="context",
        limit=4,
        offset=4,
        nonce=1,
        exclude=[c["query"] for c in chips_a],
    )
    queries_a = {c["query"] for c in chips_a}
    queries_b = {c["query"] for c in chips_b}
    assert len(chips_a) == 4
    assert len(chips_b) == 4
    assert queries_a.isdisjoint(queries_b)
    # Must reference entity from the just-completed assistant answer
    all_chips = _build_conversational_and_hindsight_chips(facts, nonce=0)
    assert any("Black Sheep" in c["query"] for c in all_chips)
    assert any(c["kind"] == "hindsight" for c in all_chips)
    assert any(c["kind"] == "recent_trend" for c in all_chips)


def test_live_bug_fixes_wired() -> None:
    # 1. /insights Daily Listening Trend no longer passes undefined period_days
    insights = INSIGHTS_HTML.read_text(encoding="utf-8")
    assert "days={{ period_days }}" not in insights
    assert "days={{ period|default(30) }}" in insights

    # 2. /api/learning/summary route registered (fixes 404 in chat.js)
    paths = {getattr(r, "path", "") for r in learning_router.routes}
    assert "/api/learning/summary" in paths

    # 3. Memory tab header constrained to max-width: 100% + min-width: 0 on mobile
    css = CHAT_V6_CSS.read_text(encoding="utf-8")
    assert ".chat-inline-followups" in css
    assert "max-width: 100%;" in css
    assert "min-width: 0;" in css

    # 4. Explore period wrap + Recent Pulse scroll-top clearance
    v6 = V6_CSS.read_text(encoding="utf-8")
    assert ".explore-filters .period-selector" in v6
    assert ".recent-pulse-section" in v6

    # 5. chat.js sends live conversation context + nonce + refresh + inline followups
    js = CHAT_JS.read_text(encoding="utf-8")
    assert "function getLiveConversationContext()" in js
    assert "function appendLiveConversationParams(" in js
    assert "function renderInlineFollowups(" in js
    assert "last_assistant=" in js
    assert "state.suggestionNonce" in js

    # 6. chat-page.js delegated Memory toggle & Thread drawer fallback
    page_js = CHAT_PAGE_JS.read_text(encoding="utf-8")
    assert 'closest("[data-mem-header-toggle]")' in page_js
    assert 'closest("#chat-threads-toggle")' in page_js
