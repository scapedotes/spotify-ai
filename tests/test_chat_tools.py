"""S3 · the chat's Spotify tools: intents, gates, real calls, and the stream.

The two tools this lane adds act on the owner's account rather than reading the
database, so the tests are shaped around the two things that can go wrong
silently:

* **the intent** — "play next" must not be classified as a queue request, and
  "make me a playlist for the gym" must not be answered with a recommendation,
  because a tool that is never classified is a tool that never runs;
* **the gate** — no token, a measurably missing scope, and a non-2xx Spotify
  answer each produce *typed* data and an honest sentence, never a traceback in
  a bubble.

Every Spotify call is a fake transport (``httpx.MockTransport``) or a stand-in
client.  There is no live credential in this repository, so no test here claims
one: the ``create_playlist`` tests drive the real request-building code against a
recorded fake, and the handler tests drive the real handler against the same.
"""

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from spotify_ai.ai.handlers import HandlerResult, Intent, IntentResult
from spotify_ai.ai.handlers.playback_handler import (
    OwnerAccess,
    PlaybackHandler,
    action_from_text,
    state_payload,
)
from spotify_ai.ai.handlers.playlist_handler import PlaylistHandler, parse_request
from spotify_ai.ai.intent_classifier import IntentClassifier
from spotify_ai.services import playlist_creation


def run(coro: Any) -> Any:
    """Run one coroutine to completion (the suite's own pattern for handlers)."""
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


def _capability(*, enabled: bool, measured: bool = True, missing: tuple = ()) -> Any:
    return SimpleNamespace(
        key="transport",
        label="transport",
        enabled=enabled,
        measured=measured,
        missing=missing or (("user-modify-playback-state",) if not enabled else ()),
        reason=None,
    )


def _report(capability: Any) -> Any:
    return SimpleNamespace(capability=lambda key: capability)


def _playback_state(**overrides: Any) -> Any:
    state = SimpleNamespace(
        available=True,
        is_playing=True,
        progress_ms=1000,
        device=SimpleNamespace(id="dev-1", name="Kitchen speaker", volume_percent=40),
        track=SimpleNamespace(
            name="Teardrop",
            artists="Massive Attack",
            uri="spotify:track:teardrop",
            image_url="https://img/x.jpg",
            duration_ms=330000,
        ),
        error=None,
    )
    for key, value in overrides.items():
        setattr(state, key, value)
    return state


class FakePlaybackClient:
    """The shape ``PlaybackHandler`` speaks to, recording every command."""

    def __init__(self, state: Any = None) -> None:
        self.state = state or _playback_state()
        self.commands: list[tuple[str, dict[str, Any]]] = []
        self.queued: list[str] = []
        self.played: list[tuple[str, Any]] = []

    def read_state(self) -> Any:
        return self.state

    def read_devices(self) -> tuple[Any, ...]:
        return (self.state.device,)

    def command(self, key: str, **kwargs: Any) -> Any:
        self.commands.append((key, kwargs))
        return SimpleNamespace(
            state=self.state, detail=f"{key} accepted", accepted=True
        )

    def queue(self, uri: str, **kwargs: Any) -> Any:
        self.queued.append(uri)
        return SimpleNamespace(state=self.state, detail="queued", accepted=True)

    def play_uri(self, uri: str, **kwargs: Any) -> Any:
        self.played.append((uri, kwargs))
        return SimpleNamespace(state=self.state, detail="playing", accepted=True)


def _curated(names: list[tuple[str, str]]) -> HandlerResult:
    return HandlerResult(
        intent=Intent.QUEUE_CURATE,
        context={
            "queue": [
                {
                    "track_name": name,
                    "artist_name": artist,
                    "spotify_uri": "spotify:track:INVENTED",
                }
                for name, artist in names
            ],
            "vibe": "test vibe",
        },
    )


def _resolved(
    names: list[tuple[str, str]], *, resolved: bool = True
) -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "artist": artist,
            "uri": f"spotify:track:{index}" if resolved else None,
            "duration_ms": 200000,
            "source": "catalogue" if resolved else None,
        }
        for index, (name, artist) in enumerate(names)
    ]


# ---------------------------------------------------------------------------
# A · intents
# ---------------------------------------------------------------------------


class TestIntentRules:
    """The phrase rules come first, and they mean what they say."""

    @pytest.mark.parametrize(
        ("text", "action"),
        [
            ("pause", "pause"),
            ("resume", "resume"),
            ("play next", "next"),
            ("skip this one", "next"),
            ("go back a track", "previous"),
            ("turn it up", "volume_up"),
            ("turn it down", "volume_down"),
            ("queue this track", "queue"),
            ("transfer playback to the kitchen", "transfer"),
            ("play", "play"),
        ],
    )
    def test_transport_phrases(self, text: str, action: str) -> None:
        result = run(IntentClassifier().classify(text))
        assert result.intent is Intent.PLAYBACK_CONTROL
        assert result.params.get("action") == action
        assert result.confidence == 0.7

    @pytest.mark.parametrize(
        "text",
        [
            "make me a playlist for late night jazz",
            "build a rainy day mix",
            "create a playlist called Gym 2026 for the gym",
            "playlist named Sunday Slow",
        ],
    )
    def test_playlist_phrases(self, text: str) -> None:
        result = run(IntentClassifier().classify(text))
        assert result.intent is Intent.CREATE_PLAYLIST
        assert result.params["name"]
        assert result.params["name"].lower() != "make me a playlist"

    def test_a_recommendation_is_still_a_recommendation(self) -> None:
        """The two new rules must not swallow the intents they sit above."""
        result = run(IntentClassifier().classify("playlist vibes for dinner"))
        assert result.intent is Intent.AGENTIC_RECOMMEND

    def test_a_question_about_playback_is_not_a_command(self) -> None:
        result = run(IntentClassifier().classify("why did pause stop working"))
        assert result.intent is not Intent.PLAYBACK_CONTROL

    def test_parse_request_reads_name_and_vibe(self) -> None:
        name, vibe = parse_request("create a playlist called Gym 2026 for the gym")
        assert name == "Gym 2026"
        assert vibe == "the gym"

    def test_parse_request_invents_no_name(self) -> None:
        name, _vibe = parse_request("make me a playlist")
        assert name == "Chat mix"

    def test_action_is_derived_from_the_question_alone(self) -> None:
        assert action_from_text("could you pause for a second") == "pause"
        assert action_from_text("what is the weather") is None


# ---------------------------------------------------------------------------
# B · playback handler
# ---------------------------------------------------------------------------


class TestPlaybackHandler:
    def test_no_token_is_an_honest_answer_not_a_crash(self) -> None:
        handler = PlaybackHandler(llm=MagicMock())
        with patch(
            "spotify_ai.ai.handlers.playback_handler.owner_access",
            new=AsyncMock(return_value=OwnerAccess(token=None, report=None)),
        ):
            result = run(handler.execute({"action": "pause", "question": "pause"}))

        assert result.intent is Intent.PLAYBACK_CONTROL
        assert result.artifact["type"] == "player"
        assert result.artifact["ok"] is False
        assert result.artifact["reason"] == "no_token"
        assert result.artifact["action"] == "pause"
        assert "no token is connected" in result.answer
        assert "Settings" in result.answer

    def test_a_measurably_missing_scope_blocks_before_any_call(self) -> None:
        handler = PlaybackHandler(llm=MagicMock())
        capability = _capability(enabled=False)
        with (
            patch(
                "spotify_ai.ai.handlers.playback_handler.owner_access",
                new=AsyncMock(
                    return_value=OwnerAccess(token="tok", report=_report(capability))
                ),
            ),
            patch(
                "spotify_ai.ai.handlers.playback_handler.ConnectPlaybackClient"
            ) as client_class,
        ):
            result = run(handler.execute({"action": "pause", "question": "pause"}))

        client_class.assert_not_called()
        assert result.artifact["ok"] is False
        assert result.artifact["reason"] == "missing_scope"
        assert "user-modify-playback-state" in result.artifact["missing"]

    def test_a_command_is_issued_and_the_state_read_back(self) -> None:
        handler = PlaybackHandler(llm=MagicMock())
        fake = FakePlaybackClient()
        with (
            patch(
                "spotify_ai.ai.handlers.playback_handler.owner_access",
                new=AsyncMock(
                    return_value=OwnerAccess(
                        token="tok", report=_report(_capability(enabled=True))
                    )
                ),
            ),
            patch(
                "spotify_ai.ai.handlers.playback_handler.ConnectPlaybackClient",
                return_value=fake,
            ),
        ):
            result = run(handler.execute({"action": "pause", "question": "pause"}))

        assert fake.commands == [("pause", {})]
        assert result.artifact["ok"] is True
        assert result.artifact["state"]["is_playing"] is True
        assert result.artifact["state"]["device"]["name"] == "Kitchen speaker"
        assert result.artifact["state"]["track"]["name"] == "Teardrop"
        assert result.tool_calls == [
            {"tool": "control_playback", "params": {"action": "pause"}}
        ]

    def test_turn_it_up_moves_the_volume_from_the_read_value(self) -> None:
        handler = PlaybackHandler(llm=MagicMock())
        fake = FakePlaybackClient()
        with (
            patch(
                "spotify_ai.ai.handlers.playback_handler.owner_access",
                new=AsyncMock(
                    return_value=OwnerAccess(
                        token="tok", report=_report(_capability(enabled=True))
                    )
                ),
            ),
            patch(
                "spotify_ai.ai.handlers.playback_handler.ConnectPlaybackClient",
                return_value=fake,
            ),
        ):
            result = run(
                handler.execute({"action": "volume_up", "question": "turn it up"})
            )

        assert fake.commands == [("volume", {"volume_percent": 50})]
        assert result.artifact["action"] == "volume"

    def test_queue_uses_the_client_verb_when_it_exists(self) -> None:
        handler = PlaybackHandler(llm=MagicMock())
        fake = FakePlaybackClient()
        with (
            patch(
                "spotify_ai.ai.handlers.playback_handler.owner_access",
                new=AsyncMock(
                    return_value=OwnerAccess(
                        token="tok", report=_report(_capability(enabled=True))
                    )
                ),
            ),
            patch(
                "spotify_ai.ai.handlers.playback_handler.ConnectPlaybackClient",
                return_value=fake,
            ),
        ):
            result = run(
                handler.execute(
                    {
                        "action": "queue",
                        "question": "queue it",
                        "uri": "spotify:track:abc",
                    }
                )
            )

        assert fake.queued == ["spotify:track:abc"]
        assert result.artifact["ok"] is True

    def test_a_queued_uri_that_is_missing_asks_for_it(self) -> None:
        handler = PlaybackHandler(llm=MagicMock())
        with (
            patch(
                "spotify_ai.ai.handlers.playback_handler.owner_access",
                new=AsyncMock(
                    return_value=OwnerAccess(
                        token="tok", report=_report(_capability(enabled=True))
                    )
                ),
            ),
            patch(
                "spotify_ai.ai.handlers.playback_handler.ConnectPlaybackClient",
                return_value=FakePlaybackClient(),
            ),
        ):
            result = run(handler.execute({"action": "queue", "question": "queue it"}))

        assert result.artifact["ok"] is False
        assert result.artifact["reason"] == "needs_track"

    def test_a_client_without_a_queue_verb_uses_the_command_form(self) -> None:
        """``services/playback.py`` is another lane's: the verb may or may not exist."""
        calls: list[tuple[str, dict[str, Any]]] = []

        class CommandOnly:
            def read_state(self) -> Any:
                return _playback_state()

            def command(self, key: str, **kwargs: Any) -> Any:
                calls.append((key, kwargs))
                return SimpleNamespace(state=_playback_state(), detail="queued")

        handler = PlaybackHandler(llm=MagicMock())
        with (
            patch(
                "spotify_ai.ai.handlers.playback_handler.owner_access",
                new=AsyncMock(
                    return_value=OwnerAccess(
                        token="tok", report=_report(_capability(enabled=True))
                    )
                ),
            ),
            patch(
                "spotify_ai.ai.handlers.playback_handler.ConnectPlaybackClient",
                return_value=CommandOnly(),
            ),
        ):
            result = run(
                handler.execute(
                    {
                        "action": "queue",
                        "question": "queue it",
                        "uri": "spotify:track:z",
                    }
                )
            )

        assert calls == [("queue", {"uri": "spotify:track:z"})]
        assert result.artifact["ok"] is True

    def test_the_real_client_speaks_the_real_endpoints(self) -> None:
        """The handler drives ``ConnectPlaybackClient`` itself, over a fake wire."""
        from spotify_ai.services.playback import ConnectPlaybackClient

        seen: list[tuple[str, str]] = []

        def wire(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.url.path))
            if request.url.path == "/v1/me/player" and request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "is_playing": False,
                        "progress_ms": 1234,
                        "device": {
                            "id": "dev-1",
                            "name": "Kitchen speaker",
                            "type": "Speaker",
                            "volume_percent": 40,
                            "is_active": True,
                        },
                        "item": {
                            "name": "Teardrop",
                            "uri": "spotify:track:teardrop",
                            "duration_ms": 330000,
                            "artists": [{"name": "Massive Attack"}],
                            "album": {"images": [{"url": "https://img/x.jpg"}]},
                        },
                    },
                )
            if request.url.path == "/v1/me/player/pause":
                return httpx.Response(204)
            return httpx.Response(404)

        handler = PlaybackHandler(llm=MagicMock())
        with (
            patch(
                "spotify_ai.ai.handlers.playback_handler.owner_access",
                new=AsyncMock(
                    return_value=OwnerAccess(
                        token="tok", report=_report(_capability(enabled=True))
                    )
                ),
            ),
            patch(
                "spotify_ai.ai.handlers.playback_handler.ConnectPlaybackClient",
                side_effect=lambda token: ConnectPlaybackClient(
                    token, transport=httpx.MockTransport(wire)
                ),
            ),
        ):
            result = run(handler.execute({"action": "pause", "question": "pause"}))

        assert ("PUT", "/v1/me/player/pause") in seen
        assert ("GET", "/v1/me/player") in seen
        assert result.artifact["ok"] is True
        assert result.artifact["state"]["is_playing"] is False
        assert result.artifact["state"]["device"]["name"] == "Kitchen speaker"

    def test_state_payload_is_json_safe(self) -> None:
        payload = state_payload(_playback_state())
        assert payload["device"] == {
            "id": "dev-1",
            "name": "Kitchen speaker",
            "volume_percent": 40,
        }
        json.dumps(payload)


# ---------------------------------------------------------------------------
# C · playlist handler
# ---------------------------------------------------------------------------


class TestPlaylistHandler:
    def _execute(self, **kwargs: Any) -> HandlerResult:
        handler = PlaylistHandler(llm=MagicMock())
        curated = kwargs.pop("curated", _curated([("Teardrop", "Massive Attack")]))
        with (
            patch(
                "spotify_ai.ai.handlers.playlist_handler.QueueCurationHandler"
            ) as curator_class,
            patch(
                "spotify_ai.ai.handlers.playlist_handler.owner_access",
                new=AsyncMock(return_value=kwargs.pop("access")),
            ),
            patch(
                "spotify_ai.ai.handlers.playlist_handler.find_track_uris",
                new=AsyncMock(return_value=kwargs.pop("resolved")),
            ),
            patch(
                "spotify_ai.ai.handlers.playlist_handler.create_playlist",
                new=AsyncMock(return_value=kwargs.pop("created")),
            ),
            patch(
                "spotify_ai.ai.handlers.playlist_handler.async_session_factory",
                MagicMock(return_value=AsyncMock()),
            ),
        ):
            curator_class.return_value.execute = AsyncMock(return_value=curated)
            return run(
                handler.execute({"question": "make me a playlist for late night jazz"})
            )

    def test_no_token_keeps_the_curation_and_writes_nothing(self) -> None:
        result = self._execute(
            access=OwnerAccess(token=None, report=None),
            resolved=_resolved([("Teardrop", "Massive Attack")]),
            created={"ok": False, "error": {"reason": "no_token"}},
        )
        assert result.intent is Intent.CREATE_PLAYLIST
        assert result.artifact["ok"] is False
        assert result.artifact["reason"] == "no_token"
        assert result.artifact["tracks"], "the curated rows are still shown"
        assert "no Spotify token is connected" in result.answer

    def test_missing_playlist_scope_blocks_before_spotify(self) -> None:
        capability = SimpleNamespace(
            key="playlist_write",
            enabled=False,
            measured=True,
            missing=("playlist-modify-public", "playlist-modify-private"),
        )
        result = self._execute(
            access=OwnerAccess(token="tok", report=_report(capability)),
            resolved=_resolved([("Teardrop", "Massive Attack")]),
            created={"ok": False, "error": {"reason": "no_token"}},
        )
        assert result.artifact["ok"] is False
        assert result.artifact["reason"] == "missing_scope"
        assert result.artifact["missing"] == [
            "playlist-modify-public",
            "playlist-modify-private",
        ]

    def test_spotify_status_is_reported_with_its_code(self) -> None:
        result = self._execute(
            access=OwnerAccess(token="tok", report=_report(_capability(enabled=True))),
            resolved=_resolved([("Teardrop", "Massive Attack")]),
            created={
                "ok": False,
                "error": {
                    "reason": "spotify_status",
                    "status": 403,
                    "endpoint": "/v1/users/me/playlists",
                    "detail": "Insufficient client scope",
                },
            },
        )
        assert result.artifact["ok"] is False
        assert result.artifact["reason"] == "spotify_status"
        assert "403" in result.answer

    def test_unresolved_tracks_are_not_invented(self) -> None:
        result = self._execute(
            access=OwnerAccess(token="tok", report=_report(_capability(enabled=True))),
            resolved=_resolved([("Teardrop", "Massive Attack")], resolved=False),
            created={"ok": False, "error": {"reason": "no_token"}},
        )
        assert result.artifact["ok"] is False
        assert result.artifact["reason"] == "unresolved_tracks"

    def test_a_real_creation_returns_the_card_and_the_id(self) -> None:
        result = self._execute(
            access=OwnerAccess(token="tok", report=_report(_capability(enabled=True))),
            resolved=_resolved([("Teardrop", "Massive Attack")]),
            created={
                "ok": True,
                "id": "pl-123",
                "uri": "spotify:playlist:pl-123",
                "url": "https://open.spotify.com/playlist/pl-123",
                "name": "Late night jazz Mix",
                "description": "Curated in the chat",
                "track_count": 1,
                "snapshot_id": "snap",
                "added": 1,
            },
        )
        card = result.artifact
        assert card["type"] == "playlist"
        assert card["ok"] is True
        assert card["id"] == "pl-123"
        assert card["url"] == "https://open.spotify.com/playlist/pl-123"
        assert card["track_count"] == 1
        assert card["duration_ms"] == 200000
        assert card["tracks"] == [
            {
                "name": "Teardrop",
                "artist": "Massive Attack",
                "uri": "spotify:track:0",
                "duration_ms": 200000,
            }
        ]
        assert result.tool_calls[0]["tool"] == "create_spotify_playlist"
        assert result.tool_calls[0]["params"]["track_uris"] == ["spotify:track:0"]
        assert "pl-123" in result.answer

    def test_an_empty_curation_creates_nothing(self) -> None:
        result = self._execute(
            curated=HandlerResult(intent=Intent.QUEUE_CURATE, context={"queue": []}),
            access=OwnerAccess(token="tok", report=_report(_capability(enabled=True))),
            resolved=[],
            created={"ok": False, "error": {"reason": "no_token"}},
        )
        assert result.artifact["reason"] == "no_tracks"


# ---------------------------------------------------------------------------
# D · services/playlist_creation.py — the real request code, fake transport
# ---------------------------------------------------------------------------


def _transport(
    recorder: list[httpx.Request],
    *,
    create_status: int = 201,
    tracks_status: int = 201,
    search: dict | None = None,
    me: dict | None = None,
) -> httpx.MockTransport:
    """A fake Spotify: records requests, answers like the API does."""

    def handler(request: httpx.Request) -> httpx.Response:
        recorder.append(request)
        path = request.url.path
        if path.endswith("/me"):
            return httpx.Response(
                200, json=me or {"id": "owner-1", "display_name": "Owner"}
            )
        if path == "/v1/search":
            return httpx.Response(200, json=search or {"tracks": {"items": []}})
        if path.endswith("/playlists") and request.method == "POST":
            body = json.loads(request.content.decode())
            if create_status >= 400:
                return httpx.Response(create_status, text="Insufficient client scope")
            return httpx.Response(
                create_status,
                json={
                    "id": "pl-1",
                    "uri": "spotify:playlist:pl-1",
                    "name": body.get("name"),
                    "description": body.get("description", ""),
                    "external_urls": {
                        "spotify": "https://open.spotify.com/playlist/pl-1"
                    },
                    "tracks": {"total": 0},
                    "snapshot_id": "snap-1",
                },
            )
        if path.endswith("/tracks") and request.method == "POST":
            if tracks_status >= 400:
                return httpx.Response(tracks_status, text="bad uris")
            return httpx.Response(201, json={"snapshot_id": "snap-2"})
        return httpx.Response(404, text="unexpected path " + path)

    return httpx.MockTransport(handler)


def _client(transport: httpx.MockTransport) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=transport, headers={"Authorization": "Bearer test-token"}
    )


class TestCreatePlaylist:
    def test_creates_then_adds_in_chunks_of_one_hundred(self) -> None:
        requests: list[httpx.Request] = []
        uris = [f"spotify:track:{index}" for index in range(250)]

        async def scenario() -> dict[str, Any]:
            async with _client(_transport(requests)) as client:
                return await playlist_creation.create_playlist(
                    client, "Chunked", "desc", uris, True, "owner-1"
                )

        result = run(scenario())
        assert result["ok"] is True
        assert result["id"] == "pl-1"
        assert result["track_count"] == 250

        posts = [r for r in requests if r.method == "POST"]
        assert len(posts) == 4  # one create + three chunks
        # The URL, not just the path suffix: a doubled ``/v1`` (a base that ends
        # in /v1 plus a path that starts with it) would still end in "/playlists"
        # and would still have passed a suffix check.
        assert posts[0].url.path == "/v1/users/owner-1/playlists"
        assert posts[1].url.path == "/v1/playlists/pl-1/tracks"
        chunks = [json.loads(r.content.decode())["uris"] for r in posts[1:]]
        assert [len(chunk) for chunk in chunks] == [100, 100, 50]
        body = json.loads(posts[0].content.decode())
        assert body == {"name": "Chunked", "public": True, "description": "desc"}

    def test_no_token_is_typed_not_raised(self) -> None:
        result = run(playlist_creation.create_playlist(None, "Nope"))
        assert result["ok"] is False
        assert result["error"]["reason"] == "no_token"

    def test_a_forbidden_answer_is_a_status_error_with_a_short_detail(self) -> None:
        requests: list[httpx.Request] = []

        async def scenario() -> dict[str, Any]:
            async with _client(_transport(requests, create_status=403)) as client:
                return await playlist_creation.create_playlist(
                    client, "Denied", "", ["spotify:track:1"], False, "owner-1"
                )

        result = run(scenario())
        assert result["ok"] is False
        assert result["error"]["reason"] == "spotify_status"
        assert result["error"]["status"] == 403
        assert result["error"]["endpoint"] == "/users/owner-1/playlists"
        assert result["error"]["endpoint"].startswith("/users/")
        assert "Insufficient client scope" in result["error"]["detail"]
        assert len(result["error"]["detail"]) <= playlist_creation.BODY_EXCERPT_LIMIT

    def test_a_huge_error_body_is_truncated(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="x" * 5000)

        async def scenario() -> dict[str, Any]:
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                return await playlist_creation.create_playlist(
                    client, "Boom", "", [], False, "owner-1"
                )

        result = run(scenario())
        assert len(result["error"]["detail"]) <= playlist_creation.BODY_EXCERPT_LIMIT

    def test_the_user_id_is_read_from_the_token_when_omitted(self) -> None:
        requests: list[httpx.Request] = []

        async def scenario() -> dict[str, Any]:
            async with _client(_transport(requests)) as client:
                return await playlist_creation.create_playlist(client, "No user id")

        result = run(scenario())
        assert result["ok"] is True
        assert any(request.url.path == "/v1/me" for request in requests)


class TestFindTrackUris:
    def _db(self, rows: list[Any]) -> Any:
        result = MagicMock()
        result.fetchall.return_value = rows
        session = AsyncMock()
        session.execute = AsyncMock(return_value=result)
        return session

    def test_a_catalogue_hit_needs_no_spotify_call(self) -> None:
        db = self._db([SimpleNamespace(uri="spotify:track:catalogue")])
        resolved = run(
            playlist_creation.find_track_uris(
                [{"track_name": "Teardrop", "artist_name": "Massive Attack"}], db
            )
        )
        assert resolved[0]["uri"] == "spotify:track:catalogue"
        assert resolved[0]["source"] == "catalogue"

    def test_a_local_miss_without_a_token_stays_unresolved(self) -> None:
        db = self._db([])
        resolved = run(
            playlist_creation.find_track_uris(
                [{"track_name": "Unknown", "artist_name": "Nobody"}], db
            )
        )
        assert resolved[0]["uri"] is None

    def test_a_local_miss_falls_back_to_spotify_search(self) -> None:
        requests: list[httpx.Request] = []
        search = {
            "tracks": {
                "items": [
                    {
                        "uri": "spotify:track:found",
                        "duration_ms": 123456,
                    }
                ]
            }
        }
        db = self._db([])

        async def scenario() -> list[dict[str, Any]]:
            async with _client(_transport(requests, search=search)) as client:
                return await playlist_creation.find_track_uris(
                    [{"track_name": "Teardrop", "artist_name": "Massive Attack"}],
                    db,
                    client=client,
                )

        resolved = run(scenario())
        assert resolved[0]["uri"] == "spotify:track:found"
        assert resolved[0]["source"] == "spotify"
        assert resolved[0]["duration_ms"] == 123456
        search_requests = [r for r in requests if r.url.path == "/v1/search"]
        assert search_requests, [str(r.url) for r in requests]
        assert (
            search_requests[0].url.params["q"] == "track:Teardrop artist:Massive Attack"
        )


# ---------------------------------------------------------------------------
# E · the SSE stream — the three new event types, via the real endpoint
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_services():
    """The chat services with every collaborator mocked (the suite's pattern)."""
    with (
        patch("spotify_ai.ai.routes.LLMClient"),
        patch("spotify_ai.ai.routes.EmbeddingService"),
        patch("spotify_ai.ai.routes.MemoryStore"),
        patch("spotify_ai.ai.routes.MemoryExtractor"),
        patch("spotify_ai.ai.routes.MemoryInjector"),
        patch("spotify_ai.ai.routes.NaturalLanguageQueryEngine"),
        patch("spotify_ai.ai.routes.HybridRecommender"),
        patch("spotify_ai.ai.routes.Router"),
    ):
        from spotify_ai.ai.routes import create_chat_services

        services = create_chat_services()
        services.router = MagicMock()
        services.router.route = AsyncMock()
        services.router.generate_response = AsyncMock(return_value="")
        services.memory_injector = MagicMock()
        services.memory_injector.inject = AsyncMock(return_value=[])
        services.memory_extractor = MagicMock()
        services.memory_extractor.extract = AsyncMock()
        yield services


@pytest.fixture
def client(mock_services):
    from spotify_ai.api.main import create_app

    app = create_app()
    app.state.chat_services = mock_services
    return TestClient(app)


def _stream(client: TestClient) -> list[dict[str, Any]]:
    response = client.post(
        "/api/chat/query", json={"question": "make a playlist", "show_sql": True}
    )
    assert response.status_code == 200
    events: list[dict[str, Any]] = []
    for block in response.text.strip().split("\n\n"):
        for line in block.split("\n"):
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


PLAYLIST_CARD = {
    "type": "playlist",
    "ok": True,
    "id": "pl-9",
    "name": "Late night jazz",
    "description": "Curated in the chat",
    "url": "https://open.spotify.com/playlist/pl-9",
    "uri": "spotify:playlist:pl-9",
    "track_count": 1,
    "duration_ms": 200000,
    "cover_urls": [],
    "tracks": [
        {
            "name": "Teardrop",
            "artist": "Massive Attack",
            "uri": "spotify:track:0",
            "duration_ms": 200000,
        }
    ],
}

PLAYER_EVENT = {
    "type": "player",
    "ok": True,
    "action": "pause",
    "state": {"available": True, "is_playing": False, "device": None, "track": None},
}


class TestSseArtifacts:
    def test_a_playlist_artifact_becomes_a_playlist_event_before_the_text(
        self, client: TestClient, mock_services
    ) -> None:
        mock_services.router.route = AsyncMock(
            return_value=(
                IntentResult(intent=Intent.CREATE_PLAYLIST, confidence=0.7, params={}),
                HandlerResult(
                    intent=Intent.CREATE_PLAYLIST,
                    context={"name": "Late night jazz"},
                    answer="Created it.",
                    artifact=PLAYLIST_CARD,
                ),
            )
        )
        events = _stream(client)
        types = [event["type"] for event in events]
        assert "playlist" in types
        assert types.index("playlist") < types.index("text")
        playlist_event = next(event for event in events if event["type"] == "playlist")
        assert json.loads(playlist_event["content"]) == PLAYLIST_CARD

    def test_a_player_artifact_becomes_a_player_event(
        self, client: TestClient, mock_services
    ) -> None:
        mock_services.router.route = AsyncMock(
            return_value=(
                IntentResult(intent=Intent.PLAYBACK_CONTROL, confidence=0.7, params={}),
                HandlerResult(
                    intent=Intent.PLAYBACK_CONTROL,
                    context={"action": "pause"},
                    answer="Paused.",
                    artifact=PLAYER_EVENT,
                ),
            )
        )
        events = _stream(client)
        player = next(event for event in events if event["type"] == "player")
        payload = json.loads(player["content"])
        assert payload["action"] == "pause"
        assert payload["ok"] is True
        assert payload["state"]["is_playing"] is False

    def test_an_unknown_artifact_type_is_not_streamed(
        self, client: TestClient, mock_services
    ) -> None:
        mock_services.router.route = AsyncMock(
            return_value=(
                IntentResult(intent=Intent.UNKNOWN, confidence=0.3, params={}),
                HandlerResult(
                    intent=Intent.UNKNOWN,
                    context={},
                    answer="Nothing to do.",
                    artifact={"type": "facelift", "ok": True},
                ),
            )
        )
        events = _stream(client)
        assert {event["type"] for event in events} & {"facelift"} == set()
        assert not ({"playlist", "player"} & {event["type"] for event in events})

    def test_memory_used_follows_the_answer(
        self, client: TestClient, mock_services
    ) -> None:
        mock_services.memory_injector.used_memories = [
            {"id": 1, "text": "likes jazz", "category": "taste", "confidence": 0.8}
        ]
        mock_services.router.route = AsyncMock(
            return_value=(
                IntentResult(intent=Intent.RECALL_MEMORY, confidence=0.7, params={}),
                HandlerResult(
                    intent=Intent.RECALL_MEMORY,
                    context={},
                    answer="You like jazz.",
                ),
            )
        )
        events = _stream(client)
        types = [event["type"] for event in events]
        assert "memory_used" in types
        assert types.index("memory_used") > types.index("text")
        payload = json.loads(
            next(event for event in events if event["type"] == "memory_used")["content"]
        )
        assert payload["count"] == 1
        assert payload["memories"][0] == {
            "id": 1,
            "text": "likes jazz",
            "category": "taste",
            "confidence": 0.8,
        }

    def test_an_injector_without_used_memories_emits_nothing(
        self, client: TestClient, mock_services
    ) -> None:
        del mock_services.memory_injector.used_memories
        mock_services.router.route = AsyncMock(
            return_value=(
                IntentResult(intent=Intent.UNKNOWN, confidence=0.3, params={}),
                HandlerResult(intent=Intent.UNKNOWN, context={}, answer="Hi."),
            )
        )
        events = _stream(client)
        assert "memory_used" not in {event["type"] for event in events}

    def test_an_empty_recall_is_not_a_pill(
        self, client: TestClient, mock_services
    ) -> None:
        mock_services.memory_injector.used_memories = []
        mock_services.router.route = AsyncMock(
            return_value=(
                IntentResult(intent=Intent.UNKNOWN, confidence=0.3, params={}),
                HandlerResult(intent=Intent.UNKNOWN, context={}, answer="Hi."),
            )
        )
        assert "memory_used" not in {event["type"] for event in _stream(client)}


class TestUsedMemories:
    """The ``memory_used`` payload is read off the *real* injector (S4's file)."""

    def test_the_injectors_property_is_read_as_a_list(self) -> None:
        from unittest.mock import MagicMock

        from spotify_ai.ai.memory import injector as injector_module
        from spotify_ai.ai.routes import _used_memories

        injector = injector_module.MemoryInjector(memory_store=MagicMock())
        assert run(_used_memories(injector)) is None

        injector_module.note_used(
            [
                {
                    "id": 7,
                    "memory_text": "loves late-night jazz",
                    "memory_type": "taste",
                    "confidence": 0.82,
                }
            ]
        )
        payload = run(_used_memories(injector))
        assert payload == {
            "count": 1,
            "memories": [
                {
                    "id": 7,
                    "text": "loves late-night jazz",
                    "category": "taste",
                    "confidence": 0.82,
                }
            ],
        }

    def test_a_callable_reader_is_accepted_too(self) -> None:
        from spotify_ai.ai.routes import _used_memories

        class WithMethod:
            def used_memories(self) -> list[dict[str, Any]]:
                return [{"id": 1, "text": "likes bass", "category": "taste"}]

        assert run(_used_memories(WithMethod()))["count"] == 1

    def test_an_unreadable_reader_does_not_break_the_turn(self) -> None:
        from spotify_ai.ai.routes import _used_memories

        class Broken:
            def used_memories(self) -> list[dict[str, Any]]:
                raise RuntimeError("store down")

        assert run(_used_memories(Broken())) is None


# ---------------------------------------------------------------------------
# F · the browser half — the shapes chat.js must handle
# ---------------------------------------------------------------------------


class TestChatClientContract:
    """Static checks on the client: every event type has a case, and the card has
    an API.  (A DOM harness would need jsdom, which this repo does not ship.)"""

    ENGINE = "src/spotify_ai/web/static/chat.js"
    CARD = "src/spotify_ai/web/static/js/chat-playlist-card.js"
    TEMPLATE = "src/spotify_ai/web/templates/partials/_playlist_card.html"

    def _read(self, path: str) -> str:
        from pathlib import Path

        return Path(path).read_text(encoding="utf-8")

    @pytest.mark.parametrize("event_type", ["playlist", "player", "memory_used"])
    def test_every_new_event_has_a_case(self, event_type: str) -> None:
        assert f'case "{event_type}"' in self._read(self.ENGINE)

    def test_an_unknown_card_payload_is_ignored(self) -> None:
        engine = self._read(self.ENGINE)
        assert 'playlistCard.type !== "playlist"' in engine
        assert "window.ChatPlaylistCard" in engine

    def test_unknown_artifacts_fall_through_the_switch(self) -> None:
        """The switch has no ``default`` case: an unknown type renders nothing."""
        engine = self._read(self.ENGINE)
        switch_start = engine.index("function handleEvent(event, bubble)")
        switch_end = engine.index("function removeBubble(bubble)")
        block = engine[switch_start:switch_end]
        assert "default:" not in block

    def test_the_card_exposes_render_and_open_viewer(self) -> None:
        card = self._read(self.CARD)
        assert "window.ChatPlaylistCard = {" in card
        assert "render: render" in card
        assert "openViewer: openViewer" in card

    def test_the_card_is_driven_by_the_template_markup(self) -> None:
        template = self._read(self.TEMPLATE)
        assert 'id="chat-playlist-card-template"' in template
        assert 'data-role="play-uri"' not in template  # no invented controls
        for role in ("title", "tracks", "play-all", "viewer", "open-spotify"):
            assert f'data-role="{role}"' in template

    def test_the_pill_vocabulary_names_the_playlist_tool(self) -> None:
        engine = self._read(self.ENGINE)
        assert "Creating Spotify playlist" in engine
        assert "Recalling" in engine
