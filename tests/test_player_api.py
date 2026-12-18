"""S2 · the JSON player API: the gates, the read-back, and the local features.

The contract these tests hold the endpoint to is ``ROADMAP_AND_TODO.md`` §1.1,
and the two things real players get wrong:

* **every refusal states which refusal it is.**  No token is ``503 no_token``,
  a scope the token does not carry is ``403`` with ``missing_scopes``, and an
  action with no active Connect device is ``409 no_device`` — never a ``500``
  and never a success that leaves the UI showing something that did not happen;
* **every command answers with the state the device reported back.**  The tests
  assert the *request sequence* (modify, then read) and the verdict, including
  the case where a device accepts the call (``204``) and does not obey, which an
  optimistic UI would draw as success.

The token is a literal and the transport is ``httpx.MockTransport``: nothing in
this file touches the owner's account or the network.  The fake device is the
same one ``tests/test_playback_service.py`` uses, imported rather than copied, so
the two halves of F-3/S2 cannot drift into two different fakes.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.api import player_api
from spotify_ai.db.session import get_db
from spotify_ai.services import playback, spotify_scopes
from spotify_ai.web.player_routes import (
    PlaybackAccess,
    get_playback_access,
    get_playback_client,
)
from tests.test_playback_service import ITEM, TOKEN, FakeDevice

STATE_URL = "/api/spotify/player/state"
DEVICES_URL = "/api/spotify/player/devices"
TOKEN_URL = "/api/spotify/player/token"
COMMAND_URL = "/api/spotify/player/command"
FEATURES_URL = "/api/spotify/player/features"

#: What a read-only token carries: the poll works, the transport does not.
READ_SCOPES = (
    "user-read-private",
    "user-read-email",
    "user-read-playback-state",
    "user-read-currently-playing",
)
WRITE_SCOPE = "user-modify-playback-state"
STREAMING_SCOPE = "streaming"


def scope_string(*scopes: str) -> str:
    return " ".join(scopes)


def access_for(*scopes: str, token: str | None = TOKEN) -> PlaybackAccess:
    return PlaybackAccess(
        token=token,
        report=spotify_scopes.build_report(scope_string(*scopes), source="test"),
    )


class FakeDb:
    """The one query the features endpoint makes, without a database."""

    def __init__(self, row: Any) -> None:
        self.row = row
        self.statements: list[Any] = []

    async def execute(self, statement: Any) -> Any:
        self.statements.append(statement)
        row = self.row
        return SimpleNamespace(scalar_one_or_none=lambda: row)


@pytest.fixture(scope="module")
def jinja_env() -> Any:
    """The app's own template loader, so the macros render exactly as pages do."""
    from pathlib import Path

    from jinja2 import Environment, FileSystemLoader
    from spotify_ai.web import pages

    templates = Path(pages.__file__).resolve().parent / "templates"
    return Environment(loader=FileSystemLoader(str(templates)), autoescape=True)


def feature_row() -> SimpleNamespace:
    return SimpleNamespace(
        track_id=42,
        danceability=0.51,
        energy=0.78,
        loudness=-5.6,
        speechiness=0.04,
        acousticness=0.09,
        instrumentalness=0.0,
        liveness=0.14,
        valence=0.36,
        tempo=118.4,
    )


@pytest.fixture
def app() -> FastAPI:
    app = FastAPI()
    app.include_router(player_api.router)
    return app


def client_for(
    app: FastAPI,
    *,
    access: PlaybackAccess | None = None,
    device: FakeDevice | None = None,
    db_row: Any = "empty",
) -> tuple[TestClient, FakeDevice]:
    """The app with the gate and the client replaced — never a real token."""
    fake = device if device is not None else FakeDevice()
    app.dependency_overrides[get_playback_access] = lambda: (
        access if access is not None else access_for(*READ_SCOPES, WRITE_SCOPE)
    )
    app.dependency_overrides[get_playback_client] = fake.client
    app.dependency_overrides[get_db] = lambda: FakeDb(
        None if db_row == "empty" else db_row
    )
    return TestClient(app), fake


# ---------------------------------------------------------------------------
# The gates
# ---------------------------------------------------------------------------


class TestTheGatesStateTheirReason:
    def test_no_token_is_a_503_that_says_no_token(self, app: FastAPI) -> None:
        client, fake = client_for(app, access=access_for(token=None))
        for method, url, body in (
            ("get", STATE_URL, None),
            ("get", DEVICES_URL, None),
            ("get", TOKEN_URL, None),
            ("post", COMMAND_URL, {"action": "pause"}),
        ):
            response = getattr(client, method)(url, **({"json": body} if body else {}))
            assert response.status_code == 503, (url, response.text)
            payload = response.json()
            assert payload["reason"] == "no_token"
            assert isinstance(payload["detail"], str) and payload["detail"]
        # Nothing was ever sent: no token means no transport at all.
        assert fake.requests == []

    def test_a_missing_scope_is_a_403_that_names_it(self, app: FastAPI) -> None:
        client, _ = client_for(app, access=access_for("user-read-private"))

        state = client.get(STATE_URL)
        assert state.status_code == 403
        assert sorted(state.json()["missing_scopes"]) == [
            "user-read-currently-playing",
            "user-read-playback-state",
        ]
        assert state.json()["reason"] == "missing_scope"

        command = client.post(COMMAND_URL, json={"action": "pause"})
        assert command.status_code == 403
        assert command.json()["missing_scopes"] == [WRITE_SCOPE]

    def test_an_unmeasured_token_is_not_reported_as_missing_scopes(
        self, app: FastAPI
    ) -> None:
        client, _ = client_for(
            app,
            access=PlaybackAccess(
                token=TOKEN,
                report=spotify_scopes.build_report(None, source="test"),
            ),
        )
        response = client.get(STATE_URL)
        assert response.status_code == 403
        assert response.json()["reason"] == "scopes_unmeasured"
        assert response.json()["missing_scopes"] == []

    def test_a_quota_pause_is_a_calm_unavailable_state(
        self, app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A temporary Spotify rate limit is not a 502 console error."""
        client, fake = client_for(app)
        fake.read_status = 429
        seen_scopes: list[str] = []

        def _blocked(scope: str = "read") -> float:
            seen_scopes.append(scope)
            return 120.0

        monkeypatch.setattr(
            player_api.spotify_rate_limit,
            "is_quota_blocked",
            _blocked,
        )
        response = client.get(STATE_URL)
        assert response.status_code == 200
        payload = response.json()
        assert seen_scopes == ["read"]
        assert payload["available"] is False
        assert payload["reason"] == "rate_limited"
        assert payload["track"] is None
        assert payload["retry_after_seconds"] == 120
        assert "rate limit" in payload["detail"].lower()
        assert payload["error"] == payload["detail"]

    def test_frontend_rate_limit_200_contract_preserves_local_state_and_disables_mood_queue(
        self,
    ) -> None:
        """Regression guard for 200 {available:false, reason:'rate_limited'} polls."""
        root = Path(__file__).resolve().parent.parent
        mood_js = (
            root / "src" / "spotify_ai" / "web" / "static" / "js" / "mood-queue.js"
        ).read_text(encoding="utf-8")
        assert "payload.available === false" in mood_js
        assert "setEnabled(false)" in mood_js

        player_js = (
            root / "src" / "spotify_ai" / "web" / "static" / "js" / "player.js"
        ).read_text(encoding="utf-8")
        assert "payload.available === false" in player_js
        assert 'lastState.source === "preview" || isSdkActiveDevice()' in player_js
        assert "state.error || state.detail" in player_js

    def test_no_active_device_is_a_409(self, app: FastAPI) -> None:
        client, fake = client_for(
            app,
            device=FakeDevice(active=False),
            access=access_for(*READ_SCOPES, WRITE_SCOPE),
        )

        state = client.get(STATE_URL)
        assert state.status_code == 200
        assert state.json()["device"] is None
        assert state.json()["controls"] == ["transfer"]

        command = client.post(COMMAND_URL, json={"action": "next"})
        assert command.status_code == 409
        assert command.json()["reason"] == "no_device"
        assert "active Connect device" in command.json()["detail"]
        # The 409 is decided from the read, and nothing was sent to Spotify.
        assert [entry for entry in fake.requests if entry[0] != "GET"] == []

    def test_an_unknown_action_is_a_422_not_a_500(self, app: FastAPI) -> None:
        client, fake = client_for(app)
        response = client.post(COMMAND_URL, json={"action": "levitate"})
        assert response.status_code == 422
        assert response.json()["reason"] == "unknown_action"
        assert "levitate" in response.json()["detail"]
        assert fake.requests == []

    @pytest.mark.parametrize(
        ("body", "missing"),
        [
            ({"action": "seek"}, "position_ms"),
            ({"action": "volume"}, "volume_percent"),
            ({"action": "queue"}, "uri"),
            ({"action": "shuffle"}, "shuffle"),
            ({"action": "repeat"}, "repeat"),
            ({"action": "play_uri"}, "uri"),
            ({"action": "transfer"}, "device_id"),
        ],
    )
    def test_an_action_without_its_parameter_is_a_422(
        self, app: FastAPI, body: dict[str, Any], missing: str
    ) -> None:
        client, fake = client_for(app)
        response = client.post(COMMAND_URL, json=body)
        assert response.status_code == 422, response.text
        assert missing in response.json()["detail"]
        assert fake.requests == []


# ---------------------------------------------------------------------------
# The state payload
# ---------------------------------------------------------------------------


class TestTheStatePayload:
    def test_it_carries_progress_duration_and_the_controls(self, app: FastAPI) -> None:
        client, _ = client_for(app)
        payload = client.get(STATE_URL).json()

        assert payload["available"] is True
        assert payload["is_playing"] is True
        assert payload["progress_ms"] == 41_000
        assert payload["duration_ms"] == 354_000
        assert payload["progress_percent"] == 12
        assert payload["track"]["name"] == "Bohemian Rhapsody"
        assert payload["track"]["artist"] == "Queen"
        assert payload["track"]["cover_url"] == "https://i.scdn.co/image/cover"
        assert payload["device"]["name"] == "Pixel 9"
        assert payload["shuffle"] is False
        assert payload["repeat"] == "off"
        # Every action the endpoint accepts is in the payload, and vice versa.
        assert set(payload["controls"]) == set(playback.ACTION_BY_KEY)
        assert payload["read_at"] is not None

    def test_devices_names_the_active_one(self, app: FastAPI) -> None:
        client, _ = client_for(app)
        payload = client.get(DEVICES_URL).json()
        assert [device["id"] for device in payload["devices"]] == [
            "device-1",
            "device-2",
        ]
        assert payload["active_id"] == "device-1"
        assert payload["reason"] is None


# ---------------------------------------------------------------------------
# Commands: the call, then the read-back
# ---------------------------------------------------------------------------


class TestCommandsAreReadBack:
    def test_pause_posts_then_reads_back_and_agrees(self, app: FastAPI) -> None:
        client, fake = client_for(app)
        response = client.post(COMMAND_URL, json={"action": "pause"})
        assert response.status_code == 200, response.text

        payload = response.json()
        assert payload["ok"] is True
        assert payload["action"] == "pause"
        assert payload["agrees"] is True
        assert payload["state"]["is_playing"] is False
        assert '"pause"' not in payload["detail"]
        assert "playing=False" in payload["detail"]

        # The modify call, then the read — in that order, and nothing else.
        writes = [entry for entry in fake.requests if entry[0] != "GET"]
        assert writes and writes[0][:2] == ("PUT", "/v1/me/player/pause")
        assert fake.requests[-1][:2] == ("GET", "/v1/me/player")

    def test_a_device_that_ignores_shuffle_is_reported_as_disagreeing(
        self, app: FastAPI
    ) -> None:
        client, fake = client_for(app)
        payload = client.post(
            COMMAND_URL, json={"action": "shuffle", "shuffle": True}
        ).json()

        assert payload["ok"] is True  # the call was accepted…
        assert payload["agrees"] is False  # …and the device did not change
        assert "shuffle=false" in payload["detail"]
        writes = [entry for entry in fake.requests if entry[0] != "GET"]
        assert writes[0][:2] == ("PUT", "/v1/me/player/shuffle")
        assert "state=true" in writes[0][2]

    def test_repeat_is_sent_as_the_stated_state(self, app: FastAPI) -> None:
        client, fake = client_for(app)
        client.post(COMMAND_URL, json={"action": "repeat", "repeat": "context"})
        writes = [entry for entry in fake.requests if entry[0] != "GET"]
        assert writes[0][:2] == ("PUT", "/v1/me/player/repeat")
        assert "state=context" in writes[0][2]

    def test_play_uri_of_a_track_sends_a_uris_body(self, app: FastAPI) -> None:
        client, fake = client_for(app)
        payload = client.post(
            COMMAND_URL, json={"action": "play_uri", "uri": ITEM["uri"]}
        ).json()

        assert payload["ok"] is True
        assert payload["agrees"] is True
        writes = [entry for entry in fake.requests if entry[0] != "GET"]
        assert writes[0][:2] == ("PUT", "/v1/me/player/play")
        assert ITEM["uri"] in writes[0][3]
        assert '"uris"' in writes[0][3]

    def test_play_uri_of_an_album_sends_a_context_uri(self, app: FastAPI) -> None:
        client, fake = client_for(app)
        client.post(
            COMMAND_URL,
            json={"action": "play_uri", "uri": "spotify:album:1DFixLWuPkv3KT3TnV35m3"},
        )
        writes = [entry for entry in fake.requests if entry[0] != "GET"]
        assert '"context_uri"' in writes[0][3]
        assert '"uris"' not in writes[0][3]

    def test_another_track_than_the_one_reported_disagrees(self, app: FastAPI) -> None:
        client, _ = client_for(app)
        payload = client.post(
            COMMAND_URL,
            json={"action": "play_uri", "uri": "spotify:track:some-other-track"},
        ).json()
        assert payload["agrees"] is False
        assert "spotify:track:4uLU6hMCjMI75M1A2tKUQC" in payload["detail"]

    def test_queue_posts_the_uri_in_the_query_and_claims_no_agreement(
        self, app: FastAPI
    ) -> None:
        client, fake = client_for(app)
        payload = client.post(
            COMMAND_URL, json={"action": "queue", "uri": ITEM["uri"]}
        ).json()

        assert payload["ok"] is True
        assert payload["agrees"] is None
        assert "queue" in payload["detail"]
        writes = [entry for entry in fake.requests if entry[0] != "GET"]
        assert writes[0][:2] == ("POST", "/v1/me/player/queue")
        assert "uri=spotify%3Atrack%3A" in writes[0][2]

    def test_an_explicit_device_id_is_aimed_at(self, app: FastAPI) -> None:
        client, fake = client_for(app)
        client.post(COMMAND_URL, json={"action": "next", "device_id": "device-2"})
        writes = [entry for entry in fake.requests if entry[0] != "GET"]
        assert writes[0][:2] == ("POST", "/v1/me/player/next")
        assert "device_id=device-2" in writes[0][2]


# ---------------------------------------------------------------------------
# The token endpoint and the SDK verdict
# ---------------------------------------------------------------------------


class TestTheTokenEndpoint:
    def test_streaming_is_reported_only_when_the_token_carries_it(
        self, app: FastAPI
    ) -> None:
        client, _ = client_for(
            app, access=access_for(*READ_SCOPES, WRITE_SCOPE, STREAMING_SCOPE)
        )
        payload = client.get(TOKEN_URL).json()
        assert payload["token"] == TOKEN
        assert payload["streaming"] is True
        assert payload["sdk"] == {"enabled": True, "missing": [], "reason": None}
        assert STREAMING_SCOPE in payload["scopes"]

    def test_without_the_streaming_scope_the_reason_names_it(
        self, app: FastAPI
    ) -> None:
        client, _ = client_for(app, access=access_for(*READ_SCOPES, WRITE_SCOPE))
        payload = client.get(TOKEN_URL).json()
        assert payload["streaming"] is False
        assert payload["sdk"]["enabled"] is False
        assert payload["sdk"]["missing"] == [STREAMING_SCOPE]
        assert "streaming" in payload["sdk"]["reason"]


# ---------------------------------------------------------------------------
# GET /features — our table, and a stated 404 when we do not hold the track
# ---------------------------------------------------------------------------


class TestLocalAudioFeatures:
    def test_the_five_radar_features_come_from_our_table(self, app: FastAPI) -> None:
        db_row = feature_row()
        client, fake = client_for(app, db_row=db_row)
        payload = client.get(FEATURES_URL, params={"spotify_id": ITEM["id"]}).json()

        assert payload["available"] is True
        assert payload["source"] == "local"
        assert set(payload["radar"]) == set(player_api.RADAR_FEATURES)
        assert payload["radar"]["tempo"] == pytest.approx(118.4)
        assert payload["radar"]["energy"] == pytest.approx(0.78)
        assert payload["track_id"] == 42
        # The radar is never drawn from a Spotify call.
        assert fake.requests == []

    def test_a_whole_uri_is_accepted_as_the_id(self, app: FastAPI) -> None:
        client, _ = client_for(app, db_row=feature_row())
        payload = client.get(FEATURES_URL, params={"spotify_id": ITEM["uri"]}).json()
        assert payload["spotify_id"] == ITEM["id"]

    def test_a_track_we_do_not_hold_is_a_404_with_its_reason(
        self, app: FastAPI
    ) -> None:
        client, _ = client_for(app)  # FakeDb returns None: no row
        response = client.get(FEATURES_URL, params={"spotify_id": "not-stored"})
        assert response.status_code == 404
        assert response.json()["reason"] == "no_audio_features"
        assert "not-stored" in response.json()["detail"]

    def test_the_query_targets_the_spotify_uri_column(self, app: FastAPI) -> None:
        db = FakeDb(feature_row())
        app.dependency_overrides[get_db] = lambda: db
        TestClient(app).get(FEATURES_URL, params={"spotify_id": ITEM["id"]})
        sql = str(db.statements[0])
        assert "track_features" in sql
        assert "tracks.spotify_uri" in sql


# ---------------------------------------------------------------------------
# The per-card transport (partials/_play_button.html), rendered the way the
# pages render it
# ---------------------------------------------------------------------------


class TestTheCardTransport:
    """The ▶ on a card is the same contract the endpoint enforces, in markup."""

    def render(self, env, call: str) -> str:
        template = env.from_string(
            "{% from 'partials/_play_button.html' import play_pause_button, "
            "queue_button, card_transport with context %}" + call
        )
        return template.render()

    def test_a_real_uri_renders_an_enabled_play_button(self, jinja_env) -> None:
        markup = self.render(
            jinja_env,
            "{{ play_pause_button('spotify:track:abc', 'Queen', 'Bohemian Rhapsody') }}",
        )
        assert 'data-play-uri="spotify:track:abc"' in markup
        assert "disabled" not in markup.split(">")[0]
        assert 'aria-label="Play Bohemian Rhapsody by Queen"' in markup
        assert "play-btn--shadow" in markup

    def test_a_synthetic_local_uri_is_disabled_with_the_reason(self, jinja_env) -> None:
        markup = self.render(
            jinja_env,
            "{{ play_pause_button('local:track:deadbeef', '', 'Nightshift') }}",
        )
        assert 'data-play-uri=""' in markup
        assert "disabled" in markup
        assert "No Spotify URI is stored" in markup

    def test_a_bare_spotify_id_builds_the_track_uri(self, jinja_env) -> None:
        markup = self.render(
            jinja_env,
            "{{ play_pause_button(none, 'Queen', 'Bohemian Rhapsody', spotify_id='abc123') }}",
        )
        assert 'data-play-uri="spotify:track:abc123"' in markup

    def test_the_queue_button_sends_its_uri(self, jinja_env) -> None:
        markup = self.render(
            jinja_env, "{{ queue_button('spotify:track:abc', 'Bohemian Rhapsody') }}"
        )
        assert 'data-queue-uri="spotify:track:abc"' in markup
        assert "queue-btn" in markup
        assert 'aria-label="Add Bohemian Rhapsody to the queue"' in markup

    def test_the_cards_wrapper_holds_the_pair(self, jinja_env) -> None:
        markup = self.render(
            jinja_env,
            "{{ card_transport('spotify:track:abc', 'Queen', 'X', queue=false) }}",
        )
        assert '<span class="play-card">' in markup
        assert "queue-btn" not in markup  # queue=false keeps the row to ▶ only


class TestLikedSongsAndPlaylistsApi:
    """Tests for /player/saved, /player/like, /playlists/mine, /create, /tracks."""

    def test_saved_tracks_returns_boolean_map_and_checks_scope(
        self, app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import httpx

        unscoped, _ = client_for(app, access=access_for("user-read-private"))
        r403 = unscoped.get("/api/spotify/player/saved?ids=t1,spotify:track:t2")
        assert r403.status_code == 403
        assert "user-library-read" in r403.json()["missing_scopes"]

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/v1/me/library/contains"
            assert request.url.params["uris"] == "spotify:track:t1,spotify:track:t2"
            return httpx.Response(200, json=[True, False])

        orig_client = httpx.AsyncClient
        monkeypatch.setattr(
            player_api.httpx,
            "AsyncClient",
            lambda *a, **kw: orig_client(transport=httpx.MockTransport(handler)),
        )

        client, _ = client_for(
            app, access=access_for("user-library-read", "user-read-private")
        )
        res = client.get("/api/spotify/player/saved?ids=t1,spotify:track:t2")
        assert res.status_code == 200
        assert res.json() == {"saved": {"t1": True, "t2": False}, "source": "spotify"}

    def test_like_and_unlike_require_scope_and_mirror_hindsight(
        self, app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from unittest.mock import AsyncMock

        import httpx

        unscoped, _ = client_for(app, access=access_for("user-library-read"))
        r403 = unscoped.put("/api/spotify/player/like", json={"spotify_id": "t1"})
        assert r403.status_code == 403
        assert r403.json()["reason"] == "missing_scope"
        assert "user-library-modify" in r403.json()["missing_scopes"]

        seen_methods: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_methods.append(request.method)
            assert request.url.path == "/v1/me/library"
            assert request.url.params["uris"] == "spotify:track:t1"
            return httpx.Response(200)

        orig_client = httpx.AsyncClient
        monkeypatch.setattr(
            player_api.httpx,
            "AsyncClient",
            lambda *a, **kw: orig_client(transport=httpx.MockTransport(handler)),
        )
        monkeypatch.setattr(
            player_api, "_sync_liked_track_local", AsyncMock(return_value=None)
        )

        fake_store = SimpleNamespace(store_memory=AsyncMock(return_value=1))
        app.state.chat_services = SimpleNamespace(memory_store=fake_store)

        client, _ = client_for(app, access=access_for("user-library-modify"))
        put_res = client.put(
            "/api/spotify/player/like",
            json={"uri": "spotify:track:t1", "name": "Midnight", "artist": "M83"},
        )
        assert put_res.status_code == 200
        assert put_res.json() == {"ok": True, "spotify_id": "t1", "liked": True}
        fake_store.store_memory.assert_awaited_once()
        assert "Midnight" in fake_store.store_memory.call_args.args[2]

        del_res = client.delete("/api/spotify/player/like?spotify_id=t1")
        assert del_res.status_code == 200
        assert del_res.json() == {"ok": True, "spotify_id": "t1", "liked": False}
        assert seen_methods == ["PUT", "DELETE"]

    def test_playlists_mine_create_and_add_tracks(
        self, app: FastAPI, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from unittest.mock import AsyncMock

        import httpx

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/me/playlists":
                return httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "id": "pl_1",
                                "name": "Late Night",
                                "tracks": {"total": 12},
                                "images": [{"url": "https://img/1.jpg"}],
                                "owner": {"display_name": "willexmen"},
                                "public": False,
                                "external_urls": {
                                    "spotify": "https://open.spotify.com/playlist/pl_1"
                                },
                            }
                        ]
                    },
                )
            if request.url.path == "/v1/playlists/pl_1/items":
                return httpx.Response(201, json={"snapshot_id": "snap_1"})
            return httpx.Response(404)

        orig_client = httpx.AsyncClient
        monkeypatch.setattr(
            player_api.httpx,
            "AsyncClient",
            lambda *a, **kw: orig_client(transport=httpx.MockTransport(handler)),
        )
        monkeypatch.setattr(
            player_api.playlist_creation,
            "create_playlist",
            AsyncMock(
                return_value={
                    "ok": True,
                    "id": "pl_new",
                    "name": "Quick Mix",
                    "url": "https://open.spotify.com/playlist/pl_new",
                    "track_count": 1,
                }
            ),
        )
        fake_store = SimpleNamespace(store_memory=AsyncMock(return_value=2))
        app.state.chat_services = SimpleNamespace(memory_store=fake_store)

        client, _ = client_for(
            app,
            access=access_for(
                "playlist-read-private",
                "playlist-read-collaborative",
                "playlist-modify-public",
                "playlist-modify-private",
            ),
        )

        mine = client.get("/api/spotify/playlists/mine")
        assert mine.status_code == 200
        assert mine.json()["playlists"][0]["id"] == "pl_1"

        created = client.post(
            "/api/spotify/playlists/create",
            json={"name": "Quick Mix", "uris": ["spotify:track:abc"]},
        )
        assert created.status_code == 200
        assert created.json()["playlist"]["id"] == "pl_new"

        added = client.post(
            "/api/spotify/playlists/pl_1/tracks",
            json={"uri": "t9", "name": "Track 9", "artist": "Artist"},
        )
        assert added.status_code == 200
        assert added.json()["added"] == 1
        assert added.json()["snapshot_id"] == "snap_1"
