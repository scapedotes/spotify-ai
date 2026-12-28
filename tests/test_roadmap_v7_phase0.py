"""Regression tests for Roadmap v7 Phase 0 — Full-Screen Mobile Chat & P0 Stabilization."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.runtime_llm import PROVIDERS
from spotify_ai.analytics.cache import global_query_cache
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.web.pages import _PLAYLIST_HUB_PAGE_SIZE, source_label

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = REPO_ROOT / "src" / "spotify_ai" / "web"


def test_p0_1_full_screen_mobile_chat_and_zero_dead_void() -> None:
    """Studio & chat-v6 CSS must eliminate the 162-243px blank void on /."""
    studio_css = (WEB_DIR / "static" / "css" / "studio.css").read_text()
    chat_v6_css = (WEB_DIR / "static" / "css" / "chat-v6.css").read_text()

    assert (
        'body:not([data-chat-page="true"]):has(#mini-player:not([hidden]))'
        in studio_css
    )
    assert 'body[data-chat-page="true"] .chat-layout' in chat_v6_css
    assert "padding-bottom: 0 !important;" in chat_v6_css
    assert ".chat-np-pill" in chat_v6_css
    assert "right: 0 !important;" in chat_v6_css


def test_p0_2_slim_mobile_mini_player_and_chat_header_pill() -> None:
    """Mobile mini-player hides secondary transport buttons and keeps Heart + Play/Pause."""
    mini_html = (WEB_DIR / "templates" / "partials" / "_mini_player.html").read_text()
    player_css = (WEB_DIR / "static" / "css" / "player.css").read_text()
    player_js = (WEB_DIR / "static" / "js" / "player.js").read_text()
    chat_html = (WEB_DIR / "templates" / "chat.html").read_text()

    assert 'id="mp-like"' in mini_html
    assert "mini-player-btn--secondary" in mini_html
    assert ".mini-player-btn--secondary" in player_css
    assert 'id="chat-np-pill"' in chat_html
    assert '"chat-np-pill"' in player_js
    assert "if (isChatPage) {" in player_js


def test_p0_3_playlist_hub_pagination_and_clean_studio_copy() -> None:
    """/playlists hub paginates, defaults hide_empty, and guards Undo on undoable_ids."""
    hub_html = (WEB_DIR / "templates" / "playlist_hub.html").read_text()
    studio_html = (WEB_DIR / "templates" / "studio.html").read_text()

    assert _PLAYLIST_HUB_PAGE_SIZE == 24
    assert 'data-testid="playlist-hub-pager"' in hub_html
    assert 'name="hide_empty"' in hub_html
    assert "undoable_ids" in hub_html
    assert 'data-ask-chat="true"' in hub_html
    assert "write-back is D-9" not in studio_html
    assert (
        "row {{ row.playlist_track_id }} in playlist {{ row.playlist_id }}"
        not in studio_html
    )


def test_p0_4_listening_stats_prefers_live_totals_over_stale_matview() -> None:
    """When daily_listening lags behind (16 plays vs 331 live), listening_stats uses 331."""

    async def _run() -> None:
        global_query_cache.clear()
        session = AsyncMock(spec=AsyncSession)
        service = AnalyticsService(session)
        with (
            patch.object(
                service,
                "_fetch_all",
                AsyncMock(
                    return_value=[
                        {
                            "listen_date": date(2026, 12, 28),
                            "total_plays": 16,
                            "total_hours": 1.0,
                        }
                    ]
                ),
            ),
            patch.object(
                service,
                "_fetch_one",
                AsyncMock(
                    return_value={
                        "unique_artists": 147,
                        "unique_tracks": 239,
                        "fallback_plays": 331,
                        "fallback_hours": 18.4,
                    }
                ),
            ),
        ):
            stats = await service.listening_stats(
                date(2026, 11, 28), date(2026, 12, 28)
            )
            assert stats.total_plays == 331
            assert stats.total_hours == 18.4
            assert stats.unique_tracks == 239

    asyncio.run(_run())


def test_p0_4_daily_trend_falls_back_when_matview_has_single_stale_day() -> None:
    """A 30-day trend with only 1 matview row falls back to live listening_history."""

    async def _run() -> None:
        global_query_cache.clear()
        session = AsyncMock(spec=AsyncSession)
        service = AnalyticsService(session)
        mv_rows = [{"date": date(2026, 12, 28), "plays": 16, "hours": 1.0}]
        live_rows = [
            {"date": date(2026, 12, 26), "plays": 42, "hours": 2.3},
            {"date": date(2026, 12, 27), "plays": 55, "hours": 3.1},
            {"date": date(2026, 12, 28), "plays": 16, "hours": 1.0},
        ]
        with patch.object(
            service, "_fetch_all", AsyncMock(side_effect=[mv_rows, live_rows, []])
        ):
            trend = await service.daily_trend(days=30)
            assert len(trend) == 3
            assert sum(item.plays for item in trend) == 113

    asyncio.run(_run())


def test_p0_4_history_dedupes_live_poller_and_maps_label() -> None:
    """Adjacent live_poller + Spotify plays within 180s collapse and label cleanly."""
    assert source_label("live_poller") == "Live Player"

    t0 = datetime(2026, 12, 28, 18, 0, 0, tzinfo=UTC)
    r_live = SimpleNamespace(
        play_id=101,
        spotify_uri="spotify:track:abc123",
        name="Help I'm Alive",
        artist_name="Metric",
        observed_at=t0,
        source="live_poller",
    )
    r_spot = SimpleNamespace(
        play_id=100,
        spotify_uri="spotify:track:abc123",
        name="Help I'm Alive",
        artist_name="Metric",
        observed_at=t0 - timedelta(seconds=45),
        source="spotify_recent",
    )
    r_later = SimpleNamespace(
        play_id=99,
        spotify_uri="spotify:track:abc123",
        name="Help I'm Alive",
        artist_name="Metric",
        observed_at=t0 - timedelta(minutes=10),
        source="spotify_recent",
    )
    deduped = AnalyticsService._dedupe_recent_plays([r_live, r_spot, r_later])
    assert len(deduped) == 2
    assert deduped[0].source == "spotify_recent"
    assert deduped[1].play_id == 99


def test_p0_4_and_p0_5_copy_hygiene_and_handoff() -> None:
    """avg_tempo excluded on Discover, OpenCode Zen distinct, LiteLLM port copy fixed, handoff lossless."""
    discover_js = (WEB_DIR / "static" / "js" / "discover-hub.js").read_text()
    chat_js = (WEB_DIR / "static" / "chat.js").read_text()
    sheet_js = (WEB_DIR / "static" / "js" / "chat-sheet.js").read_text()
    settings_js = (WEB_DIR / "static" / "js" / "settings.js").read_text()

    assert "avg_tempo: true" in discover_js
    assert 'if (p === "opencode") return "OpenCode Zen";' in chat_js
    assert "var seeded = seedFromShareParams();" in chat_js
    assert "syncFullHref" in sheet_js
    assert "Spotify quota breaker: unavailable" in settings_js
    assert "port 4000" not in str(PROVIDERS["litellm"]["note"])
