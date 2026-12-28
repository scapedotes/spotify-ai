"""Regression tests for Roadmap v7 Phase 2 — Fast-Path Latency Engine & Slow DB Query Indexes."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai import fast_path
from spotify_ai.ai.agent import (
    _MAX_CONVO_TURNS,
    _MAX_HISTORY_MSG_CHARS,
    _MAX_SYSTEM_CONTEXT_CHARS,
    _trim_convo_messages,
    _trim_system_context,
)
from spotify_ai.ai.handlers import Intent

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_p2_1_fast_path_playback_and_top_stats_matchers() -> None:
    """Fast-path matchers catch bare transport & top-N queries while ignoring complex prompts."""
    assert fast_path.match_fast_playback("pause") == {"action": "pause"}
    assert fast_path.match_fast_playback("skip this track") == {"action": "next"}
    assert fast_path.match_fast_playback("turn shuffle on") == {
        "action": "shuffle",
        "shuffle": True,
    }
    assert fast_path.match_fast_playback("play something like Metric") is None

    assert fast_path.match_fast_top_stats("What are my top 3 tracks lately?") == {
        "kind": "tracks",
        "limit": 3,
        "period_days": 30,
    }
    assert fast_path.match_fast_top_stats("top 5 artists this week") == {
        "kind": "artists",
        "limit": 5,
        "period_days": 7,
    }
    assert (
        fast_path.match_fast_top_stats(
            "Compare my top 5 artists this month with my late-night moods and build a playlist"
        )
        is None
    )


def test_p2_1_try_fast_path_top_tracks_returns_hydrated_track_artifact() -> None:
    """Fast-path top tracks bypasses LLM and emits a tracks artifact with spotify URIs."""

    async def _run() -> None:
        fake_session_cm = AsyncMock()
        fake_session_cm.__aenter__.return_value = AsyncMock(spec=AsyncSession)
        fake_session_cm.__aexit__.return_value = False
        fake_svc = MagicMock()
        fake_svc.top_tracks = AsyncMock(
            return_value=[
                SimpleNamespace(
                    name="Help I'm Alive",
                    artist_name="Metric",
                    plays=25,
                    spotify_uri="spotify:track:abc12345",
                ),
            ]
        )
        with (
            patch(
                "spotify_ai.ai.fast_path.async_session_factory",
                return_value=fake_session_cm,
            ),
            patch("spotify_ai.ai.fast_path.AnalyticsService", return_value=fake_svc),
        ):
            hit = await fast_path.try_fast_path(
                "What are my top 3 tracks lately?", llm=MagicMock()
            )
            assert hit is not None
            intent, res = hit
            assert intent == Intent.QUERY_DB
            assert res.context["fast_path"] is True
            assert "Help I'm Alive" in (res.answer or "")
            assert res.artifact is not None
            assert res.artifact["type"] == "tracks"
            assert res.artifact["tracks"][0]["uri"] == "spotify:track:abc12345"

    asyncio.run(_run())


def test_p2_2_context_trimming_bounds_history_and_system_context() -> None:
    """Context trimming caps system recall and historical assistant turns cleanly."""
    big_sys = ["x" * 2500, "y" * 2500]
    trimmed_sys = _trim_system_context(big_sys)
    total_chars = sum(len(s) for s in trimmed_sys)
    assert total_chars <= _MAX_SYSTEM_CONTEXT_CHARS + 2

    long_history = [
        {"role": "assistant" if i % 2 else "user", "content": "a" * 3000}
        for i in range(20)
    ]
    trimmed_convo = _trim_convo_messages(long_history)
    assert len(trimmed_convo) == _MAX_CONVO_TURNS
    assert len(trimmed_convo[0]["content"]) <= _MAX_HISTORY_MSG_CHARS + 2
    # Latest user message is never truncated
    assert len(trimmed_convo[-1]["content"]) == 3000


def test_p2_3_migration_027_perf_indexes_and_rollback_exist() -> None:
    """Migration 027 creates all 6 performance indexes and rollback drops them."""
    up_sql = (
        REPO_ROOT / "migrations" / "027_roadmap_v7_perf_and_memory.sql"
    ).read_text()
    down_sql = (
        REPO_ROOT / "migrations" / "027_roadmap_v7_perf_and_memory_rollback.sql"
    ).read_text()

    for idx_name in (
        "idx_listening_history_ts_id_desc",
        "idx_listening_history_ts_track",
        "idx_tracks_spotify_uri",
        "idx_track_features_energy_valence",
        "idx_saved_tracks_added_at_desc",
        "idx_conversation_memory_lifecycle_created",
    ):
        assert idx_name in up_sql
        assert idx_name in down_sql
