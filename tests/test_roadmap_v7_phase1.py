"""Regression tests for Roadmap v7 Phase 1 — Automated NL Spotify DJ & In-Chat Track/Playlist Actions."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.agent import TOOL_SCHEMAS, ToolCallingAgent
from spotify_ai.ai.routes import ARTIFACT_EVENT_TYPES
from spotify_ai.api.player_api import CommandRequest, _AUTO_TARGET_ACTIONS, _auto_target
from spotify_ai.services import instant_dj
from spotify_ai.services.playback import PlaybackDevice, PlaybackState

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = REPO_ROOT / "src" / "spotify_ai" / "web"


def test_p1_1_universal_track_uri_hydrator_handles_inline_code_and_links() -> None:
    """chat.js must hydrate inline <code> URIs and open.spotify.com/track links while skipping <pre>."""
    chat_js = (WEB_DIR / "static" / "chat.js").read_text()
    card_js = (WEB_DIR / "static" / "js" / "chat-playlist-card.js").read_text()

    assert 'root.querySelectorAll("code")' in chat_js
    assert 'a[href*="open.spotify.com/track/"]' in chat_js
    assert 'parent.closest("pre, .chat-sql-block' in chat_js
    assert 'case "dj_mix":' in chat_js
    assert "renderDjMix: renderDjMix" in card_js
    assert "thumb_up" in card_js and "thumb_down" in card_js


def test_p1_2_auto_target_covers_queue_and_prefers_hermes_web_player() -> None:
    """_auto_target wakes Hermes Web Player over generic devices and supports queue."""
    assert "queue" in _AUTO_TARGET_ACTIONS
    dev_phone = PlaybackDevice(
        id="dev-phone",
        name="iPhone",
        kind="Smartphone",
        is_active=False,
        volume_percent=70,
        is_private_session=False,
        supports_volume=True,
    )
    dev_hermes = PlaybackDevice(
        id="dev-hermes",
        name="Hermes Web Player",
        kind="Computer",
        is_active=False,
        volume_percent=80,
        is_private_session=False,
        supports_volume=True,
    )
    state = PlaybackState(available=True, devices=(dev_phone, dev_hermes))
    body = CommandRequest(action="queue", uri="spotify:track:abc12345")
    assert _auto_target(body, state) == "dev-hermes"
    assert instant_dj.pick_preferred_device_id([dev_phone, dev_hermes]) == "dev-hermes"


def test_p1_2_mood_feature_bounds_and_select_dj_tracks() -> None:
    """Mood bounds infer energy/valence ranges and select_dj_tracks respects exclusions."""
    e_min, e_max, v_min, v_max = instant_dj.mood_feature_bounds(
        prompt="late-night Metric chill"
    )
    assert e_max is not None and e_max <= 0.6

    async def _run() -> None:
        db = AsyncMock(spec=AsyncSession)
        fake_rows = [
            {
                "uri": "spotify:track:11111111",
                "name": "Help I'm Alive",
                "artist": "Metric",
                "plays": 25,
                "energy": 0.45,
                "valence": 0.38,
            },
            {
                "uri": "spotify:track:22222222",
                "name": "Gimme Sympathy",
                "artist": "Metric",
                "plays": 19,
                "energy": 0.52,
                "valence": 0.42,
            },
        ]
        result = MagicMock()
        result.mappings.return_value.all.return_value = fake_rows
        db.execute = AsyncMock(return_value=result)

        picks = await instant_dj.select_dj_tracks(
            db,
            prompt="chill Metric",
            artist="Metric",
            limit=5,
            exclude_uris=["spotify:track:11111111"],
        )
        assert len(picks) == 1
        assert picks[0]["uri"] == "spotify:track:22222222"
        assert picks[0]["artist"] == "Metric"

    asyncio.run(_run())


def test_p1_2_play_mood_mix_registered_and_streams_dj_mix_artifact() -> None:
    """play_mood_mix is in TOOL_SCHEMAS, dj_mix & playlist_diff are in ARTIFACT_EVENT_TYPES."""
    tool_names = {t["name"] for t in TOOL_SCHEMAS}
    assert "play_mood_mix" in tool_names
    assert "dj_mix" in ARTIFACT_EVENT_TYPES
    assert "playlist_diff" in ARTIFACT_EVENT_TYPES

    async def _run() -> None:
        agent = ToolCallingAgent(llm=MagicMock())
        state: dict = {
            "intents_seen": [],
            "artifacts": {},
            "artifact_order": [],
            "extra_artifacts": [],
        }
        sample_tracks = [
            {
                "uri": "spotify:track:aaaaaaaa",
                "spotify_id": "aaaaaaaa",
                "name": "Combat Baby",
                "artist": "Metric",
                "plays": 12,
                "energy": 0.5,
                "valence": 0.4,
            },
            {
                "uri": "spotify:track:bbbbbbbb",
                "spotify_id": "bbbbbbbb",
                "name": "Gold Guns Girls",
                "artist": "Metric",
                "plays": 10,
                "energy": 0.55,
                "valence": 0.45,
            },
        ]
        fake_session_cm = AsyncMock()
        fake_session_cm.__aenter__.return_value = AsyncMock(spec=AsyncSession)
        fake_session_cm.__aexit__.return_value = False
        dev = PlaybackDevice(
            id="dev-hermes",
            name="Hermes Web Player",
            kind="Computer",
            is_active=False,
            volume_percent=80,
            is_private_session=False,
            supports_volume=True,
        )
        fake_client = MagicMock()
        fake_client.read_state.return_value = PlaybackState(
            available=True, devices=(dev,)
        )
        fake_client.command.return_value = SimpleNamespace(ok=True, detail="ok")

        with (
            patch(
                "spotify_ai.ai.agent.async_session_factory",
                return_value=fake_session_cm,
            ),
            patch(
                "spotify_ai.ai.agent.instant_dj.select_dj_tracks",
                AsyncMock(return_value=sample_tracks),
            ),
            patch(
                "spotify_ai.ai.agent.owner_access",
                AsyncMock(return_value=SimpleNamespace(token="tok-123")),
            ),
            patch(
                "spotify_ai.ai.agent.ConnectPlaybackClient",
                return_value=fake_client,
            ),
            patch("spotify_ai.ai.agent.is_quota_blocked", return_value=0.0),
        ):
            res = await agent._tool_play_mood_mix(
                {"prompt": "late-night Metric chill", "limit": 2}, state
            )
            assert res["ok"] is True
            assert res["started"] is True
            assert res["queued_count"] == 1
            assert res["device"]["name"] == "Hermes Web Player"
            assert state["artifacts"]["dj_mix"]["type"] == "dj_mix"

    asyncio.run(_run())


def test_p1_3_playlist_diff_swap_preview_and_auto_create_toggle() -> None:
    """Diff cards support preview play, live /swap-track, new-playlist save, and auto-create toggle."""
    chat_html = (WEB_DIR / "templates" / "chat.html").read_text()
    chat_js = (WEB_DIR / "static" / "chat.js").read_text()
    card_js = (WEB_DIR / "static" / "js" / "chat-playlist-card.js").read_text()

    assert 'data-setting="auto_create_playlists"' in chat_html
    assert "auto_create_playlists: false" in chat_js
    assert "/api/spotify/playlists/swap-track" in card_js
    assert 'data-diff-action", "play"' in card_js
    assert "Save playlist to Spotify" in card_js
