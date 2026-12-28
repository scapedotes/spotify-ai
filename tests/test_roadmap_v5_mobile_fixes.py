"""Regression tests for Roadmap v5 Phase 0 mobile chat, memory, and KPI fixes."""

import asyncio
import json
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import get_listening_streak, get_unique_counts_range
from spotify_ai.services.playback import ConnectPlaybackClient

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "src" / "spotify_ai" / "web"
TEMPLATES = WEB / "templates"
STATIC = WEB / "static"


def test_m01_chat_navigation_and_command_palette_routes() -> None:
    """Chat back link points to /dashboard, command palette uses canonical routes, and mobile tabbar stays enabled."""
    chat_html = (TEMPLATES / "chat.html").read_text(encoding="utf-8")
    assert 'class="chat-home-link" href="/dashboard"' in chat_html

    cmd_js = (STATIC / "js" / "command-palette.js").read_text(encoding="utf-8")
    assert '{ label: "Chat", hint: "/", href: "/", icon: "◌" }' in cmd_js
    assert (
        '{ label: "Dashboard", hint: "/dashboard", href: "/dashboard", icon: "▦" }'
        in cmd_js
    )

    chat_css = (STATIC / "css" / "chat.css").read_text(encoding="utf-8")
    assert (
        '@media (min-width: 768px) {\n  body[data-chat-page="true"] .tabbar' in chat_css
    )

    manifest = json.loads((STATIC / "manifest.webmanifest").read_text(encoding="utf-8"))
    chat_shortcut = next(s for s in manifest["shortcuts"] if s["name"] == "Chat")
    assert chat_shortcut["url"] in ("/", "/chat")


def test_m02_chat_message_overflow_and_streaming_action_guard() -> None:
    """Assistant messages constrain width to prevent 898px table/SQL overflow and hide actions while streaming."""
    chat_css = (STATIC / "css" / "chat.css").read_text(encoding="utf-8")
    assert "max-width: min(100%, 900px);" in chat_css
    assert ".chat-msg:has(.typing-cursor) .ui-chat-msg-actions" in chat_css

    style_css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert ".chat-sql-toggle svg {\n  transform: rotate(90deg);" in style_css
    assert ".chat-sql-toggle.collapsed svg {\n  transform: rotate(0deg);" in style_css


def test_m03_and_m08_provider_dedupe_toast_and_memory_pill_source() -> None:
    """OpenCode Go is deduplicated, toasts don't occlude composer, and fallback memory pill updates honestly."""
    chat_js = (STATIC / "chat.js").read_text(encoding="utf-8")
    assert 'return key === "opencode" ? "opencode_go" : key;' in chat_js
    assert "window.HermesMemory.updateSource(bubble, memSource);" in chat_js
    assert (
        "welcomeNode.querySelector('[data-chat-role=\"suggestions-insight\"]')"
        in chat_js
    )

    pill_js = (STATIC / "js" / "memory-pill.js").read_text(encoding="utf-8")
    assert "Local Memory (" in pill_js
    assert "updateSource: updateSource" in pill_js

    chat_css = (STATIC / "css" / "chat.css").read_text(encoding="utf-8")
    assert 'body[data-chat-page="true"] .chat-toast {\n  top:' in chat_css
    assert (
        'body[data-chat-page="true"] .chat-config-bar .ui-chat-model:not([open])'
        in chat_css
    )


def test_m04_and_m10_memory_tab_sticky_and_total_count() -> None:
    """Memory tab sticky header uses --color-surface, hides chat footers, and displays true payload.total."""
    chat_css = (STATIC / "css" / "chat.css").read_text(encoding="utf-8")
    header_block = chat_css.split(".chat-memory-header-bar {", 1)[1].split("}", 1)[0]
    assert "background: var(--color-surface);" in header_block
    assert "var(--color-bg)" not in header_block

    comp_css = (STATIC / "css" / "components.css").read_text(encoding="utf-8")
    assert '.chat-layout[data-chat-view="memory"] .chat-followups' in comp_css

    chat_page_js = (STATIC / "js" / "chat-page.js").read_text(encoding="utf-8")
    assert "function renderMemoryDashboard(items, totalCount)" in chat_page_js
    assert (
        "renderMemoryDashboard(payload.items || payload.memories || [], payload.total)"
        in chat_page_js
    )
    assert "avg_tempo: true" in chat_page_js


def test_m05_streak_sql_types_and_stale_mv_fallback() -> None:
    """get_listening_streak uses PostgreSQL-safe casts and listening_stats falls back when daily_listening is stale."""
    streak_sql = str(get_listening_streak(365))
    assert "CAST(:data_anchor AS TIMESTAMPTZ)" in streak_sql
    assert "CAST(ROW_NUMBER() OVER (ORDER BY listen_date) AS INTEGER)" in streak_sql

    unique_sql = str(get_unique_counts_range())
    assert "fallback_plays" in unique_sql
    assert "fallback_hours" in unique_sql

    async def _run() -> None:
        session = AsyncMock(spec=AsyncSession)
        service = AnalyticsService(session=session)
        service._fetch_all = AsyncMock(return_value=[])
        service._fetch_one = AsyncMock(
            return_value={
                "unique_artists": 140,
                "unique_tracks": 217,
                "fallback_plays": 282,
                "fallback_hours": 14.5,
            }
        )
        stats = await service.listening_stats(date(2026, 11, 28), date(2026, 12, 27))
        assert stats.total_plays == 282
        assert stats.total_hours == 14.5
        assert stats.unique_artists == 140
        assert stats.unique_tracks == 217

    asyncio.run(_run())


def test_m07_playback_429_friendly_error() -> None:
    """ConnectPlaybackClient returns a clean rate-limit message on HTTP 429."""
    transport = httpx.MockTransport(
        lambda request: httpx.Response(429, headers={"Retry-After": "30"})
    )
    client = ConnectPlaybackClient(token="tok", transport=transport)
    state = client.read_state()
    assert state.available is False
    assert state.error == "Spotify rate limit active (429) — retrying shortly"


def test_m09_and_m11_liked_explore_cultural_and_clock() -> None:
    """Liked rows pass artist to play button, explore wraps pills, cultural uses theme text, and clock shows Local."""
    liked_html = (TEMPLATES / "liked.html").read_text(encoding="utf-8")
    assert 'play_pause_button(t.uri, t.artist or "", t.name, size="sm")' in liked_html

    style_css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert ".explore-filters .period-bar" in style_css

    chat_css = (STATIC / "css" / "chat.css").read_text(encoding="utf-8")
    assert ".hide-on-mobile" in chat_css

    cultural_html = (TEMPLATES / "cultural.html").read_text(encoding="utf-8")
    assert "color: var(--color-text);" in cultural_html

    clock_js = (STATIC / "js" / "clock.js").read_text(encoding="utf-8")
    assert 'if (tz === "UTC" || tz === "Etc/UTC") return "Local";' in clock_js
