"""Tests for Insights Hindsight deduplication, Recent Pulse widget, and tab upgrades."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from spotify_ai.services.learning_service import _dedupe_and_rank_memories

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "src" / "spotify_ai" / "web" / "templates"
STATIC_JS = ROOT / "src" / "spotify_ai" / "web" / "static" / "js"


def test_dedupe_and_rank_memories_collapses_duplicates_and_ranks_taste_first() -> None:
    now = datetime.now(UTC)
    rows = [
        SimpleNamespace(
            id=1,
            memory_text="Created Spotify playlist 'Trft' (1 tracks).",
            memory_type="preference",
            pinned_at=None,
            created_at=now,
        ),
        SimpleNamespace(
            id=2,
            memory_text="Created Spotify playlist 'Trft' (1 tracks).",
            memory_type="preference",
            pinned_at=None,
            created_at=now,
        ),
        SimpleNamespace(
            id=3,
            memory_text="Created Spotify playlist 'Trft' (1 tracks).",
            memory_type="preference",
            pinned_at=None,
            created_at=now,
        ),
        SimpleNamespace(
            id=4,
            memory_text="Loves 1980s post-punk and melancholic late-night synthwave.",
            memory_type="preference",
            pinned_at=None,
            created_at=now,
        ),
        SimpleNamespace(
            id=5,
            memory_text="Always prefer underground Nordic electronic cuts.",
            memory_type="directive",
            pinned_at=now,
            created_at=now,
        ),
    ]
    ranked = _dedupe_and_rank_memories(rows, provenance="Hindsight", limit=10)
    assert len(ranked) == 3
    # Pinned comes first, then rich taste memory, then collapsed noisy 1-track log last
    assert ranked[0]["id"] == 5
    assert ranked[0]["pinned"] is True
    assert ranked[1]["id"] == 4
    assert ranked[1]["bucket"] == "taste"
    assert ranked[2]["id"] == 1
    assert ranked[2]["count"] == 3
    assert ranked[2]["bucket"] == "activity"


def test_recent_pulse_mounted_on_insights_and_discover() -> None:
    partial = (TEMPLATES / "partials" / "_recent_pulse.html").read_text(
        encoding="utf-8"
    )
    assert "data-recent-pulse" in partial
    assert "data-rp-create-playlist" in partial
    assert "data-rp-explore-chat" in partial
    assert 'data-rp-window="today"' in partial
    assert 'data-rp-window="week"' in partial

    js = (STATIC_JS / "recent-pulse.js").read_text(encoding="utf-8")
    assert "/api/recommend/listening-seeds" in js
    assert "/api/spotify/playlists/export" in js
    assert 'credentials: "same-origin"' in js

    insights_html = (TEMPLATES / "insights.html").read_text(encoding="utf-8")
    discover_html = (TEMPLATES / "discover.html").read_text(encoding="utf-8")
    assert "partials/_recent_pulse.html" in insights_html
    assert "partials/_recent_pulse.html" in discover_html


def test_learning_insights_js_has_filters_and_per_item_chat_playlist_actions() -> None:
    js = (STATIC_JS / "learning-insights.js").read_text(encoding="utf-8")
    assert "data-learned-filter" in js
    assert "Explore this learned taste insight" in js
    assert "Build a 15-track Spotify playlist" in js
    assert 'credentials: "same-origin"' in js


def test_history_time_machine_year_review_explore_and_liked_have_chat_and_playlist_actions() -> (
    None
):
    history = (TEMPLATES / "history.html").read_text(encoding="utf-8")
    assert "Playlist from Recent" in history
    assert "Similar to Recent" in history

    tm = (TEMPLATES / "time_machine.html").read_text(encoding="utf-8")
    assert "Compare Eras in Chat" in tm
    assert "Throwback Playlist" in tm
    assert "Explore {{ year.year }}" in tm

    yr = (TEMPLATES / "year_review.html").read_text(encoding="utf-8")
    assert "Ask Chat about" in yr
    assert "throwback playlist" in yr

    explore = (TEMPLATES / "explore.html").read_text(encoding="utf-8")
    assert "Ask Chat" in explore
    assert "Build Playlist" in explore

    liked = (TEMPLATES / "liked.html").read_text(encoding="utf-8")
    assert "Explore similar tracks in Chat" in liked
