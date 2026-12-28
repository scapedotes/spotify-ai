"""Regression tests for Roadmap v6 Phase 2: player SSE stream and sticky player."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from spotify_ai.api import player_api
from spotify_ai.api.main import create_app
from spotify_ai.services import spotify_scopes
from spotify_ai.services.playback import PlaybackState
from spotify_ai.web.player_routes import (
    PlaybackAccess,
    get_playback_access,
    get_playback_client,
)

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "spotify_ai" / "web" / "static"
TEMPLATES = ROOT / "src" / "spotify_ai" / "web" / "templates"
STREAM_URL = "/api/spotify/player/stream"
READ_SCOPES = (
    "user-read-private",
    "user-read-email",
    "user-read-playback-state",
    "user-read-currently-playing",
)


def _access(*scopes: str, token: str | None = "test-token") -> PlaybackAccess:
    return PlaybackAccess(
        token=token,
        report=spotify_scopes.build_report(" ".join(scopes), source="test"),
    )


def _fake_request(poller: Any = None) -> Any:
    app_state = SimpleNamespace(playback_poller=poller)
    return SimpleNamespace(
        app=SimpleNamespace(state=app_state),
        is_disconnected=AsyncMock(return_value=False),
    )


def test_player_stream_requires_token_and_now_playing_scope() -> None:
    """The SSE endpoint uses the same explicit refusal gates as /state."""
    app = FastAPI()
    app.include_router(player_api.router)
    app.dependency_overrides[get_playback_client] = lambda: None

    app.dependency_overrides[get_playback_access] = lambda: _access(
        *READ_SCOPES, token=None
    )
    no_token = TestClient(app).get(STREAM_URL)
    assert no_token.status_code == 503
    assert no_token.json()["reason"] == "no_token"

    app.dependency_overrides[get_playback_access] = lambda: _access("user-read-private")
    missing_scope = TestClient(app).get(STREAM_URL)
    assert missing_scope.status_code == 403
    assert missing_scope.json()["reason"] == "missing_scope"
    assert "user-read-playback-state" in missing_scope.json()["missing_scopes"]


def test_player_stream_response_is_sse_with_no_buffering_headers() -> None:
    """The endpoint answers text/event-stream and disables proxy buffering."""
    state = PlaybackState(available=True, is_playing=False)
    poller = SimpleNamespace(
        get_snapshot=lambda: state,
        observe_and_dispatch=AsyncMock(return_value=[]),
    )
    request = _fake_request(poller)

    response = asyncio.run(
        player_api.player_stream(
            request,
            access=_access(*READ_SCOPES),
            client=None,
        )
    )
    assert isinstance(response, StreamingResponse)
    assert response.media_type == "text/event-stream"
    assert response.headers["cache-control"] == "no-cache, no-transform"
    assert response.headers["x-accel-buffering"] == "no"

    async def _close() -> None:
        await response.body_iterator.aclose()

    asyncio.run(_close())


def test_player_stream_emits_state_frame_then_heartbeat_without_duplicates() -> None:
    """Unchanged snapshots are not re-sent; a heartbeat keeps the connection alive."""
    state = PlaybackState(
        available=True,
        is_playing=True,
        progress_ms=1000,
        duration_ms=240000,
    )
    snapshots = [state]
    poller = SimpleNamespace(
        get_snapshot=lambda: snapshots[0],
        observe_and_dispatch=AsyncMock(return_value=[]),
    )
    request = _fake_request(poller)

    async def _collect() -> list[str]:
        stream = player_api._player_state_stream(
            request,
            poller,
            None,
            tick_s=0.01,
            heartbeat_s=0.0,
            max_frames=2,
        )
        first = await anext(stream)
        second = await anext(stream)
        await stream.aclose()
        return [first, second]

    first, second = asyncio.run(_collect())
    assert first.startswith("event: state\ndata: ")
    payload = json.loads(first.split("data: ", 1)[1].strip())
    assert payload["available"] is True
    assert payload["is_playing"] is True
    assert payload["progress_ms"] == 1000
    assert second == ": heartbeat\n\n"


def test_player_js_uses_event_source_with_polling_fallback() -> None:
    """player.js consumes the SSE stream and keeps the 20s poll as fallback."""
    player_js = (STATIC / "js" / "player.js").read_text(encoding="utf-8")

    assert 'stream: "/api/spotify/player/stream"' in player_js
    assert "new EventSource(API.stream)" in player_js
    assert 'addEventListener("state"' in player_js
    assert 'applyState(payload, "stream")' in player_js
    assert "streamSource.onerror" in player_js
    assert "var POLL_MS = 20 * 1000;" in player_js
    assert "window.setInterval(pollIfVisible, adaptivePollMs())" in player_js


def test_always_on_mini_player_has_idle_wake_like_and_ask_chat() -> None:
    """The mini player stays visible when connected idle and exposes drawer actions."""
    mini = (TEMPLATES / "partials" / "_mini_player.html").read_text(encoding="utf-8")
    player_js = (STATIC / "js" / "player.js").read_text(encoding="utf-8")

    assert 'id="pd-wake"' in mini
    assert "Tap to connect / resume playback" in mini
    assert 'id="pd-like"' in mini
    assert 'id="pd-ask"' in mini
    assert "Ask Chat about this track" in mini

    assert (
        '": "Tap to connect / resume"' in player_js
        or "Tap to connect / resume" in player_js
    )
    assert (
        "var connected = !!(state && (state.available || state.connected));"
        in player_js
    )
    assert "if (hasTrack || playing || connected) {" in player_js
    assert 'on("pd-wake", "click", wakePlayback)' in player_js
    assert 'on("pd-like", "click"' in player_js
    assert 'on("pd-ask", "click"' in player_js
    assert "window.SpotifyChatSheet.open" in player_js


def test_player_partial_renders_on_an_app_page() -> None:
    """The drawer actions ship inside the shell-free app page render."""
    client = TestClient(create_app())
    response = client.get("/discover")
    assert response.status_code == 200
    html = response.text
    assert 'data-testid="mini-player"' in html
    assert 'id="pd-wake"' in html
    assert 'id="pd-like"' in html
    assert 'id="pd-ask"' in html
