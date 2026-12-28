"""v6 chatbox: minimalist full-screen layout + personal evolving suggestions."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from spotify_ai.ai.routes import SuggestionFacts, build_suggestions

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "spotify_ai" / "web"
CHAT_HTML = (WEB / "templates" / "chat.html").read_text(encoding="utf-8")
CHAT_JS = (WEB / "static" / "chat.js").read_text(encoding="utf-8")
CHAT_CSS = (WEB / "static" / "css" / "chat.css").read_text(encoding="utf-8")
TOKENS = (WEB / "static" / "css" / "design-tokens.css").read_text(encoding="utf-8")
BASE_HTML = (WEB / "templates" / "base.html").read_text(encoding="utf-8")


def _facts(**overrides) -> SuggestionFacts:
    facts = SuggestionFacts(
        plays=[
            {
                "track": "Vessel",
                "artist": "Nine Inch Nails",
                "uri": "spotify:track:abc",
                "ts": datetime(2026, 11, 8, 18, 5, tzinfo=UTC),
            }
        ],
        top_artists=[
            {"name": "Radiohead", "plays": 12},
            {"name": "Portishead", "plays": 7},
        ],
        top_tracks=[
            {
                "name": "Pyramid Song",
                "artist": "Radiohead",
                "uri": "spotify:track:def",
                "plays": 9,
            }
        ],
        memories=[
            {"text": "Loves late-night ambient music for focus", "type": "preference"},
            {
                "text": "Engages in long unbroken listening sessions",
                "type": "behavioral_pattern",
            },
            {
                "text": "Prefers warm analog textures over harsh synths",
                "type": "sentimental",
            },
        ],
        last_message=(
            "You played Radiohead and Pyramid Song heavily this month, especially "
            "late at night."
        ),
        recent_messages=[
            {"role": "user", "content": "What have I played most this month?"},
            {"role": "assistant", "content": "You played Radiohead 12 times."},
        ],
        turn_count=4,
        has_token=False,
    )
    for key, value in overrides.items():
        setattr(facts, key, value)
    return facts


def test_chat_layout_is_full_screen_and_minimal() -> None:
    assert 'class="chat-home-link"' in CHAT_HTML
    assert 'data-chat-role="suggestions-insight"' in CHAT_HTML
    assert 'body[data-chat-page="true"] .sidebar' in CHAT_CSS
    assert 'body[data-chat-page="true"] .app-header' in CHAT_CSS
    assert 'body[data-chat-page="true"] .chat-rails' in CHAT_CSS
    assert "height: 100dvh" in CHAT_CSS
    assert ".chat-suggestions-insight" in CHAT_CSS
    assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in CHAT_CSS


def test_modern_font_and_theme_tokens() -> None:
    assert '"Inter"' in TOKENS
    assert '"JetBrains Mono"' in TOKENS
    assert "/static/css/fonts.css" in BASE_HTML
    assert "fonts.googleapis.com" not in BASE_HTML
    # Dark surfaces were neutralized off the old navy palette.
    assert "--color-surface-card: #1b1b1f;" in TOKENS
    assert "--color-surface-input: #202025;" in TOKENS


def test_dynamic_placeholder_and_readable_markdown_renderer() -> None:
    assert "paintDynamicPlaceholder" in CHAT_JS
    assert "Ask: " in CHAT_JS
    assert "inlineMarkdown" in CHAT_JS
    assert "chat-table-wrap" in CHAT_JS
    assert "blockquote" in CHAT_JS
    assert "<ol" in CHAT_JS or '"<" + tag' in CHAT_JS
    assert "heading[1].length" in CHAT_JS


def test_suggestions_mix_memory_and_conversation_and_rotate() -> None:
    context = build_suggestions(_facts(), surface="context", limit=8, offset=0)
    kinds = [chip["kind"] for chip in context]
    assert kinds.count("memory") >= 2
    assert kinds.count("conversation") >= 3
    assert any("late-night ambient" in chip["query"] for chip in context)
    assert any(
        "Pyramid Song" in chip["query"] or "Radiohead" in chip["query"]
        for chip in context
    )

    page = build_suggestions(_facts(), surface="page", limit=6, offset=0)
    page_kinds = [chip["kind"] for chip in page]
    assert page_kinds[0].startswith("top_")
    assert "memory" in page_kinds, "welcome suggestions must include a memory chip"
    assert len(page) == 6
    assert all(chip.get("why") for chip in page)

    first = [
        chip["query"]
        for chip in build_suggestions(_facts(), surface="context", limit=6, offset=0)
    ]
    second = [
        chip["query"]
        for chip in build_suggestions(_facts(), surface="context", limit=6, offset=1)
    ]
    assert first != second, "suggestions must change on rotation"


def test_suggestions_evolve_with_conversation_depth() -> None:
    shallow = _facts(
        turn_count=1,
        last_message="Here is a quick answer about Radiohead.",
        recent_messages=[{"role": "user", "content": "What should I play?"}],
    )
    deep = _facts(
        turn_count=5,
        last_message=(
            "You played Radiohead and Pyramid Song heavily; try building a set "
            "around that mood."
        ),
        recent_messages=[
            {"role": "user", "content": "What should I play next?"},
            {"role": "assistant", "content": "Try Radiohead and Pyramid Song."},
        ],
    )
    shallow_labels = {
        chip["label"]
        for chip in build_suggestions(shallow, surface="context", limit=8)
        if chip["kind"] == "conversation"
    }
    deep_labels = {
        chip["label"]
        for chip in build_suggestions(deep, surface="context", limit=8)
        if chip["kind"] == "conversation"
    }
    assert deep_labels - shallow_labels, "deeper threads should earn new follow-ups"
    assert any("Pyramid Song" in label for label in deep_labels)
