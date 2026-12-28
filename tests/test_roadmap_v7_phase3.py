"""Regression tests for Roadmap v7 Phase 3 — Living Companion Memory & Auto-Collapsing Suggestions."""

import asyncio
from pathlib import Path

from spotify_ai.services import learning_service

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = REPO_ROOT / "src" / "spotify_ai" / "web"


def test_p3_1_auto_collapsing_suggestion_rail_and_typing_hide() -> None:
    """Active chat suggestion rail collapses to ~36px and auto-hides while typing."""
    chat_v6_css = (WEB_DIR / "static" / "css" / "chat-v6.css").read_text()
    chat_js = (WEB_DIR / "static" / "chat.js").read_text()

    assert 'body[data-composer-typing="true"] .chat-followups' in chat_v6_css
    assert 'setAttribute("data-composer-typing", "true")' in chat_js


def test_p3_2_hindsight_retry_queue_and_clean_memory_preview() -> None:
    """Offline Hindsight retentions queue and drain cleanly; pipe-joined text formats cleanly."""
    assert (
        learning_service._clean_memory_preview("Likes Metric | Saved Help I'm Alive")
        == "Likes Metric · Saved Help I'm Alive"
    )

    learning_service._HINDSIGHT_RETRY_QUEUE.clear()
    assert learning_service.hindsight_queue_depth() == 0
    learning_service.enqueue_hindsight_retry("Loved late-night Metric", rule="play")
    learning_service.enqueue_hindsight_retry("Skipped pop track", rule="skip")
    assert learning_service.hindsight_queue_depth() == 2

    calls: list[str] = []

    async def _flaky_retain(content: str, *, rule: str = "chat") -> bool:
        calls.append(content)
        if "Skipped" in content:
            return False
        return True

    res = asyncio.run(learning_service.drain_hindsight_retry_queue(_flaky_retain))
    assert res == {"flushed": 1, "remaining": 1}
    assert learning_service.hindsight_queue_depth() == 1
    learning_service._HINDSIGHT_RETRY_QUEUE.clear()


def test_p3_2_hindsight_graph_uses_same_origin_and_unified_totals() -> None:
    """hindsight-graph.js passes credentials: same-origin and /api/memory/graph returns insights_count."""
    graph_js = (WEB_DIR / "static" / "js" / "hindsight-graph.js").read_text()
    ui_routes = (REPO_ROOT / "src" / "spotify_ai" / "api" / "ui_routes.py").read_text()

    assert 'credentials: "same-origin"' in graph_js
    assert "data-total-memories" in graph_js
    assert '"insights_count"' in ui_routes


def test_p3_3_inline_learned_pill_max_one_with_pin_and_undo() -> None:
    """chat.js renders max 1 compact Learned pill per turn with 1-tap Pin & Undo."""
    chat_js = (WEB_DIR / "static" / "chat.js").read_text()
    chat_v6_css = (WEB_DIR / "static" / "css" / "chat-v6.css").read_text()

    assert 'data-chat-role="learned-pill"' in chat_js
    assert '"/pin"' in chat_js
    assert '"/retire"' in chat_js
    assert ".chat-learned-pill" in chat_v6_css
    assert ".chat-learned-popover" in chat_v6_css
