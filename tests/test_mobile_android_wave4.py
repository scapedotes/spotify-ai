"""Wave 4 · Mobile & Android Web Browser + Backend Excellence tests.

Covers the five Wave 4 deliverables:

* **M1** Android virtual keyboard & ``visualViewport`` resilience on ``/chat``
  (``chat.js`` ``syncPageKeyboard`` / ``--chat-keyboard-inset-num`` /
  ``data-chat-keyboard="open"``, plus ``chat.css`` rules);
* **M2** Android OS ``navigator.mediaSession`` lock-screen & notification shade
  transport controls (``player.js`` ``MediaMetadata``, ``playbackState``,
  ``setPositionState``, and ``play``/``pause``/``previoustrack``/``nexttrack``/``seekto``);
* **M3** Android PWA Web Share Target (``manifest.webmanifest`` ``share_target``
  → ``/chat``), ``/chat`` query pre-seeding (``?q=``, ``?url=``, ``?text=``,
  ``?title=``), and native mobile Share button (``data-role="share"`` using
  ``navigator.share`` + clipboard fallback) on in-chat playlist cards;
* **M4** Mobile touch swipe gestures (``#mini-player`` swipe-up → open drawer,
  ``#player-drawer`` swipe-down → close drawer) and Android pull-to-refresh
  ``overscroll-behavior`` protection;
* **M5** Backend ``ETag`` / ``304 Not Modified`` conditional responses on
  ``GET /api/spotify/player/state`` & ``GET /api/spotify/player/devices``
  (``player_api.py``) + client ``If-None-Match``, in-flight poll deduplication,
  and ``navigator.connection`` Save-Data / slow-radio adaptive polling.
"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI

from spotify_ai.api import player_api
from tests.test_player_api import (
    DEVICES_URL,
    READ_SCOPES,
    STATE_URL,
    WRITE_SCOPE,
    access_for,
    client_for,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = REPO_ROOT / "src" / "spotify_ai" / "web" / "static"
TEMPLATES_DIR = REPO_ROOT / "src" / "spotify_ai" / "web" / "templates"


class TestM1AndroidVirtualKeyboardResilience:
    def test_chat_js_syncs_visual_viewport_keyboard_inset(self) -> None:
        chat_js = (STATIC_DIR / "chat.js").read_text(encoding="utf-8")
        assert "syncPageKeyboard" in chat_js
        assert "window.visualViewport" in chat_js
        assert "--chat-keyboard-inset-num" in chat_js
        assert 'setAttribute("data-chat-keyboard"' in chat_js
        assert 'classList.toggle("is-keyboard-open"' in chat_js

    def test_chat_css_collapses_bottom_chrome_when_keyboard_is_open(self) -> None:
        chat_css = (STATIC_DIR / "css" / "chat.css").read_text(encoding="utf-8")
        assert '.chat-layout[data-chat-keyboard="open"]' in chat_css
        assert "--chat-keyboard-inset-num" in chat_css
        assert "body.is-keyboard-open" in chat_css
        assert "overscroll-behavior-y: contain" in chat_css


class TestM2AndroidMediaSessionControls:
    def test_player_js_wires_media_session_metadata_and_action_handlers(self) -> None:
        player_js = (STATIC_DIR / "js" / "player.js").read_text(encoding="utf-8")
        assert "mediaSession" in player_js
        assert "MediaMetadata" in player_js
        assert "setPositionState" in player_js
        for action in ("play", "pause", "previoustrack", "nexttrack", "seekto"):
            assert f'"{action}"' in player_js
        assert "syncMediaSession" in player_js


class TestM3AndroidShareTargetAndNativeShare:
    def test_manifest_declares_share_target_to_chat(self) -> None:
        manifest = json.loads(
            (STATIC_DIR / "manifest.webmanifest").read_text(encoding="utf-8")
        )
        assert "share_target" in manifest
        st = manifest["share_target"]
        assert st["action"] == "/chat"
        assert st["method"] == "GET"
        assert st["params"] == {"title": "title", "text": "text", "url": "url"}

    def test_chat_js_seeds_composer_from_share_query_params(self) -> None:
        chat_js = (STATIC_DIR / "chat.js").read_text(encoding="utf-8")
        assert "seedFromShareParams" in chat_js
        assert "open\\.spotify\\.com" in chat_js
        assert 'setAttribute("data-chat-shared", "true")' in chat_js

    def test_playlist_card_template_and_js_expose_native_share_action(self) -> None:
        tpl = (TEMPLATES_DIR / "partials" / "_playlist_card.html").read_text(
            encoding="utf-8"
        )
        js = (STATIC_DIR / "js" / "chat-playlist-card.js").read_text(encoding="utf-8")
        assert 'data-role="share"' in tpl
        assert 'data-role="share"' in js
        assert "navigator.share" in js
        assert "navigator.clipboard" in js


class TestM4MobileTouchGesturesAndOverscroll:
    def test_player_js_binds_swipe_up_and_swipe_down_gestures(self) -> None:
        player_js = (STATIC_DIR / "js" / "player.js").read_text(encoding="utf-8")
        assert "touchstart" in player_js
        assert "touchend" in player_js
        assert "dy <= -36" in player_js
        assert "dy >= 48" in player_js

    def test_player_css_contains_overscroll_and_touch_action(self) -> None:
        player_css = (STATIC_DIR / "css" / "player.css").read_text(encoding="utf-8")
        assert "overscroll-behavior: contain;" in player_css
        assert "touch-action: pan-y;" in player_css
        assert "touch-action: manipulation;" in player_css


class TestM5BackendEtagAndMobileAdaptivePolling:
    def test_player_state_returns_etag_and_304_when_unchanged(self) -> None:
        app = FastAPI()
        app.include_router(player_api.router)
        client, _ = client_for(app, access=access_for(*READ_SCOPES, WRITE_SCOPE))

        first = client.get(STATE_URL)
        assert first.status_code == 200
        etag = first.headers.get("etag")
        assert etag and etag.startswith('W/"')
        assert first.headers.get("cache-control") == "private, no-cache"

        second = client.get(STATE_URL, headers={"If-None-Match": etag})
        assert second.status_code == 304
        assert second.text == ""
        assert second.headers.get("etag") == etag

        # Wildcard If-None-Match is also honoured.
        wildcard = client.get(STATE_URL, headers={"If-None-Match": "*"})
        assert wildcard.status_code == 304

        # A stale ETag returns 200 with full JSON payload.
        stale = client.get(STATE_URL, headers={"If-None-Match": 'W/"0000000000000000"'})
        assert stale.status_code == 200
        assert stale.json()["track"]["name"] == "Bohemian Rhapsody"

    def test_player_devices_returns_etag_and_304_when_unchanged(self) -> None:
        app = FastAPI()
        app.include_router(player_api.router)
        client, _ = client_for(app, access=access_for(*READ_SCOPES, WRITE_SCOPE))

        first = client.get(DEVICES_URL)
        assert first.status_code == 200
        etag = first.headers.get("etag")
        assert etag and etag.startswith('W/"')

        second = client.get(DEVICES_URL, headers={"If-None-Match": etag})
        assert second.status_code == 304
        assert second.text == ""

    def test_player_js_sends_if_none_match_and_adapts_poll_interval_on_save_data(
        self,
    ) -> None:
        player_js = (STATIC_DIR / "js" / "player.js").read_text(encoding="utf-8")
        assert "If-None-Match" in player_js
        assert "notModified" in player_js
        assert "adaptivePollMs" in player_js
        assert "saveData" in player_js
        assert "slow-2g" in player_js
