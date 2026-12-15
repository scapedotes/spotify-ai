"""Focused overhaul tests: Hindsight migrations, full Spotify chat tools, and live suggestions."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from spotify_ai.ai.agent import TOOL_SCHEMAS, ToolCallingAgent
from spotify_ai.ai.handlers.playback_handler import (
    ACTIONS,
    PlaybackHandler,
    action_from_text,
)
from spotify_ai.ai.routes import SuggestionFacts, build_suggestions

ROOT = Path(__file__).resolve().parent.parent


def test_hindsight_migration_024_is_idempotent_and_reversible() -> None:
    fwd = (ROOT / "migrations" / "024_hindsight_memory_sync.sql").read_text()
    rb = (ROOT / "migrations" / "024_hindsight_memory_sync_rollback.sql").read_text()

    assert "CREATE TABLE IF NOT EXISTS lifecycle.hindsight_sync_state" in fwd
    assert "ON CONFLICT (memory_id) DO NOTHING" in fwd
    assert "INSERT INTO lifecycle.memory_entry" in fwd
    assert "DROP TABLE IF EXISTS lifecycle.hindsight_sync_state" in rb
    assert "DELETE FROM public.conversation_memory" not in rb


def test_spotify_tool_schemas_cover_full_playback_and_playlist_ops() -> None:
    by_name = {t["name"]: t["input_schema"]["properties"] for t in TOOL_SCHEMAS}

    pb_actions = set(by_name["control_playback"]["action"]["enum"])
    assert {
        "play",
        "pause",
        "resume",
        "next",
        "previous",
        "seek",
        "shuffle",
        "repeat",
        "queue",
        "transfer",
        "devices",
        "volume_up",
        "volume_down",
    }.issubset(pb_actions)
    assert "position_ms" in by_name["control_playback"]
    assert "shuffle" in by_name["control_playback"]
    assert "repeat_state" in by_name["control_playback"]

    pl_actions = set(by_name["create_or_update_playlist"]["action"]["enum"])
    assert {"create", "add_tracks", "remove_tracks", "reorder_tracks"}.issubset(
        pl_actions
    )
    assert "range_start" in by_name["create_or_update_playlist"]
    assert "insert_before" in by_name["create_or_update_playlist"]


def test_playback_action_from_text_parses_extended_controls() -> None:
    assert "seek" in ACTIONS
    assert "shuffle" in ACTIONS
    assert "repeat" in ACTIONS
    assert "devices" in ACTIONS
    assert action_from_text("Turn shuffle on") == "shuffle"
    assert action_from_text("Repeat this track") == "repeat"
    assert action_from_text("Seek to 1:20") == "seek"
    assert action_from_text("Show available devices") == "devices"


@pytest.mark.asyncio
async def test_playback_handler_no_token_emits_recovery_card() -> None:
    handler = PlaybackHandler(llm=MagicMock())
    with patch(
        "spotify_ai.ai.handlers.playback_handler.owner_access",
        new=AsyncMock(
            return_value=MagicMock(token=None, report=None, error="no_token")
        ),
    ):
        res = await handler.execute({"action": "play"})

    assert res.context["ok"] is False
    assert res.context["reason"] == "no_token"
    assert res.artifact is not None
    assert res.artifact["recovery"]["settings_url"] == "/settings"
    assert res.artifact["recovery"]["open_spotify_url"] == "https://open.spotify.com"


@pytest.mark.asyncio
async def test_playback_handler_404_rejection_marks_not_ok_with_recovery() -> None:
    handler = PlaybackHandler(llm=MagicMock())
    fake_access = MagicMock(token="tok", report=None, error=None)
    fake_result = MagicMock(
        accepted=False,
        status_code=404,
        detail="PUT /me/player/pause answered 404",
        state=MagicMock(
            available=False,
            is_playing=False,
            device=None,
            track=None,
            error="no_device",
        ),
        devices=[],
    )
    with (
        patch(
            "spotify_ai.ai.handlers.playback_handler.owner_access",
            new=AsyncMock(return_value=fake_access),
        ),
        patch(
            "spotify_ai.ai.handlers.playback_handler.ConnectPlaybackClient.command",
            return_value=fake_result,
        ),
    ):
        res = await handler.execute({"action": "pause"})

    assert res.context["ok"] is False
    assert res.context["reason"] == "no_device"
    assert res.artifact is not None
    assert res.artifact["ok"] is False
    assert res.artifact["recovery"]["open_spotify_url"] == "https://open.spotify.com"


@pytest.mark.asyncio
async def test_agent_playlist_remove_and_reorder_emit_artifacts() -> None:
    agent = ToolCallingAgent(llm=MagicMock())
    state: dict = {
        "session_id": "s1",
        "question": "reorder",
        "tool_calls": [],
        "memory_entries": [],
        "artifacts": {},
        "artifact_order": [],
        "intents_seen": [],
        "verified_tracks_by_uri": {
            "spotify:track:abc": {
                "name": "Song",
                "artist": "Art",
                "uri": "spotify:track:abc",
            }
        },
        "verified_tracks_by_key": {},
    }
    fake_access = MagicMock(token="tok", report=None)
    with (
        patch(
            "spotify_ai.ai.agent.owner_access", new=AsyncMock(return_value=fake_access)
        ),
        patch.object(
            ToolCallingAgent,
            "_async_reorder_playlist_tracks",
            new=AsyncMock(return_value=True),
        ),
        patch.object(
            ToolCallingAgent,
            "_async_remove_playlist_tracks",
            new=AsyncMock(return_value=True),
        ),
    ):
        r1 = await agent._tool_create_or_update_playlist(
            {
                "action": "reorder_tracks",
                "playlist_id": "pl1",
                "range_start": 0,
                "insert_before": 3,
            },
            state,
        )
        assert r1["ok"] is True
        assert state["artifacts"]["player"]["action"] == "reorder_tracks"

        r2 = await agent._tool_create_or_update_playlist(
            {
                "action": "remove_tracks",
                "playlist_id": "pl1",
                "tracks": [
                    {"name": "Song", "artist": "Art", "uri": "spotify:track:abc"}
                ],
            },
            state,
        )
        assert r2["ok"] is True
        assert state["artifacts"]["player"]["action"] == "remove_tracks"


def test_dynamic_suggestions_incorporate_now_playing_track_and_device() -> None:
    facts = SuggestionFacts(
        top_artists=[{"name": "Radiohead", "plays": 25}],
        active_track_name="Nude",
        active_track_artist="Radiohead",
        active_device_name="MacBook Pro",
        has_token=True,
    )
    chips = build_suggestions(facts, surface="context", limit=4, offset=0)
    queries = " ".join(c["query"] for c in chips)
    assert "Nude" in queries
    assert any(c["kind"] == "now_playing" for c in chips)
