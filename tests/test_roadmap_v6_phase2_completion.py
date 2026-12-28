"""Roadmap v6 Phase 2 completion: track cards, preview-first diff, 24h Undo, quota hygiene."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from spotify_ai.api import player_api
from spotify_ai.services import playlist_creation, playlist_undo, prompt_playlist

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "spotify_ai" / "web" / "static"
TEMPLATES = ROOT / "src" / "spotify_ai" / "web" / "templates"


def test_in_chat_track_cards_and_action_sheet_wiring() -> None:
    chat_js = (STATIC / "chat.js").read_text(encoding="utf-8")
    card_js = (STATIC / "js" / "chat-playlist-card.js").read_text(encoding="utf-8")
    css = (STATIC / "css" / "chat-v6.css").read_text(encoding="utf-8")

    assert "function enhanceTrackUris" in chat_js
    assert "spotify:track:" in chat_js
    assert "enhanceTrackUris(content)" in chat_js
    assert "function renderUriCards" in card_js
    assert "function openTrackActionSheet" in card_js
    assert 'btn.setAttribute("data-sheet-action", action)' in card_js
    assert 'addButton("Queue", "queue")' in card_js
    assert 'addButton("Add to Existing Playlist", "add-existing")' in card_js
    assert 'addButton("Add to New Playlist", "add-new")' in card_js
    assert 'data-track-action", "more"' in card_js
    assert ".chat-track-uri-card" in css
    assert "min-height: 56px" in css
    assert ".chat-track-sheet" in css


def test_preview_first_playlist_diff_card_wiring() -> None:
    card_js = (STATIC / "js" / "chat-playlist-card.js").read_text(encoding="utf-8")
    chat_js = (STATIC / "chat.js").read_text(encoding="utf-8")
    css = (STATIC / "css" / "chat-v6.css").read_text(encoding="utf-8")

    assert "function renderPlaylistDiff" in card_js
    assert 'data-diff-action", "accept"' in card_js
    assert 'data-diff-action", "swap"' in card_js
    assert 'data-diff-action", "reject"' in card_js
    assert 'data-diff-action", "confirm"' in card_js
    assert 'data-diff-action", "undo"' in card_js
    assert "/undo" in card_js
    assert 'case "playlist_diff"' in chat_js
    assert ".chat-playlist-diff" in css
    assert "renderPlaylistDiff: renderPlaylistDiff" in card_js


def test_compute_playlist_diff_adds_removes_and_keeps() -> None:
    current = [
        {"name": "A", "artist": "X", "uri": "spotify:track:a"},
        {"name": "B", "artist": "Y", "uri": "spotify:track:b"},
    ]
    proposed = [
        {"name": "B", "artist": "Y", "uri": "spotify:track:b"},
        {"name": "C", "artist": "Z", "uri": "spotify:track:c"},
    ]
    diff = prompt_playlist.compute_playlist_diff(current, proposed)
    assert diff["add_count"] == 1
    assert diff["remove_count"] == 1
    assert diff["keep_count"] == 1
    assert diff["adds"][0]["uri"] == "spotify:track:c"
    assert diff["removes"][0]["uri"] == "spotify:track:a"


def test_refine_request_supports_preview_accept_reject() -> None:
    body = player_api.RefinePlaylistRequest(
        instruction="make it slower",
        preview=True,
        accepted_uris=["spotify:track:1"],
        rejected_uris=["spotify:track:2"],
    )
    assert body.preview is True
    assert body.accepted_uris == ["spotify:track:1"]
    assert body.rejected_uris == ["spotify:track:2"]
    assert player_api.PromptPlaylistRequest(
        prompt="slow post-punk", preview=True
    ).preview


def test_undo_route_and_snapshot_model_registered() -> None:
    paths = {route.path for route in player_api.router.routes}
    assert "/api/spotify/playlists/{playlist_id}/undo" in paths
    schema = (ROOT / "migrations" / "026_roadmap_v6.sql").read_text(encoding="utf-8")
    assert "playlist_undo_snapshot" in schema
    assert "expires_at" in schema


@pytest.mark.asyncio
async def test_record_snapshot_sets_24h_expiry() -> None:
    added: list[object] = []
    db = SimpleNamespace(add=added.append, flush=AsyncMock())
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    payload = await playlist_undo.record_snapshot(
        db,
        playlist_id="pl1",
        previous_uris=["spotify:track:old"],
        new_uris=["spotify:track:new"],
        reason="drop slow songs",
        now=now,
    )
    row = added[0]
    assert row.expires_at == now + timedelta(hours=24)
    assert payload["previous_uris"] == ["spotify:track:old"]
    assert payload["expires_at"].startswith("2026-12-29T12:00:00")


@pytest.mark.asyncio
async def test_replace_playlist_tracks_batches_and_uses_rate_limit() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url)))
        return httpx.Response(200, json={"snapshot_id": "snap"})

    token = "test-token"
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        headers={"Authorization": f"Bearer {token}"},
    )
    uris = [f"spotify:track:{i}" for i in range(105)]
    result = await playlist_creation.replace_playlist_tracks(client, "pid", uris)
    await client.aclose()
    assert result["ok"] is True
    assert result["count"] == 105
    assert result["batches"] == 2
    assert [method for method, _ in calls] == ["PUT", "POST"]
    assert all("/playlists/pid/items" in url for _, url in calls)


@pytest.mark.asyncio
async def test_replace_playlist_tracks_reports_429_retry_after() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"Retry-After": "12"},
            json={"error": {"message": "rate limited"}},
        )

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        headers={"Authorization": "Bearer tok"},
    )
    result = await playlist_creation.replace_playlist_tracks(
        client, "pid", ["spotify:track:1"]
    )
    await client.aclose()
    assert result["ok"] is False
    assert result["error"]["status"] == 429
    assert result["error"]["retry_after_s"] >= 12
