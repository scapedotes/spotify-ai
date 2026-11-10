"""``Play <track> by <artist>`` — the named-track path in the chat transport tool.

The brief's example is *"Play Liquor Sto' by EARTHGANG"*, and the first live run
of this campaign proved the gap it exposes: the tool was classified correctly,
carried ``action: play``, and then played **nothing in particular**, because the
name in the sentence never became a URI.  These tests pin the two halves that
fix it — the parse, and the honest refusal when the name resolves to nothing.

Nothing here talks to Spotify: :func:`resolve_track_uri` is exercised with the
catalogue read stubbed out, and the "not found" answer is asserted as a refusal
(``reason: track_not_found``) rather than a silent fallback to something else.
"""

from __future__ import annotations

import anyio
import pytest

from spotify_ai.ai.handlers import Intent
from spotify_ai.ai.handlers.playback_handler import (
    PlaybackHandler,
    track_query_from_text,
)


class TestTheParse:
    """The sentence names a track, or it does not — never a guess."""

    @pytest.mark.parametrize(
        ("sentence", "expected"),
        [
            (
                "Play Liquor Sto' by EARTHGANG",
                {"name": "Liquor Sto'", "artist": "EARTHGANG"},
            ),
            (
                "play liquor sto by earthgang",
                {"name": "liquor sto", "artist": "earthgang"},
            ),
            (
                "put on Liquor Sto' by EARTHGANG",
                {"name": "Liquor Sto'", "artist": "EARTHGANG"},
            ),
            ("play Weightless", {"name": "Weightless", "artist": ""}),
            (
                "play the track Weightless by Marconi Union",
                {"name": "Weightless", "artist": "Marconi Union"},
            ),
        ],
    )
    def test_a_named_track_parses(
        self, sentence: str, expected: dict[str, str]
    ) -> None:
        assert track_query_from_text(sentence) == expected

    @pytest.mark.parametrize(
        "sentence",
        [
            "pause my music",
            "resume",
            "skip this",
            "next",
            "play",
            "play something",
            "play music",
            "play it again",
            "turn it up",
            "",
        ],
    )
    def test_a_transport_sentence_names_nothing(self, sentence: str) -> None:
        """These stay transport actions: inventing a track would be a lie."""
        assert track_query_from_text(sentence) is None


class _Blocked(Exception):
    """Raised by the stub to capture the handler's honest refusal."""


@pytest.fixture()
def handler() -> PlaybackHandler:
    return PlaybackHandler(llm=None)


def _run(handler: PlaybackHandler, question: str, monkeypatch):
    """Run the handler with a token present and resolution stubbed to ``None``."""

    async def fake_access():  # noqa: ANN202 — a stand-in for the broker read
        class _Cap:
            measured = False
            enabled = True
            missing: tuple[str, ...] = ()

        class _Access:
            token = "fake-token"
            error = None
            transport = _Cap()

        return _Access()

    async def fake_resolve(query, token):  # noqa: ANN001, ANN202
        return None

    monkeypatch.setattr(
        "spotify_ai.ai.handlers.playback_handler.owner_access", fake_access
    )
    monkeypatch.setattr(
        "spotify_ai.ai.handlers.playback_handler.resolve_track_uri", fake_resolve
    )
    return anyio.run(handler.execute, {"question": question})


def test_an_unfindable_name_is_refused_not_substituted(handler, monkeypatch) -> None:
    result = _run(handler, "Play Liquor Sto' by EARTHGANG", monkeypatch)
    assert result.intent is Intent.PLAYBACK_CONTROL
    assert result.artifact is not None
    assert result.artifact["ok"] is False
    assert result.artifact["reason"] == "track_not_found"
    assert "Liquor Sto'" in (result.answer or "")
    assert "EARTHGANG" in (result.answer or "")
    assert "nothing was played" in (result.answer or "").lower()


def test_a_resolved_name_becomes_the_uri_the_client_plays(handler, monkeypatch) -> None:
    """The happy path: the name resolves, and the URI is what the client gets."""
    played: dict[str, object] = {}

    async def fake_access():  # noqa: ANN202
        class _Cap:
            measured = False
            enabled = True
            missing: tuple[str, ...] = ()

        class _Access:
            token = "fake-token"
            error = None
            transport = _Cap()

        return _Access()

    async def fake_resolve(query, token):  # noqa: ANN001, ANN202
        assert query == {"name": "Liquor Sto'", "artist": "EARTHGANG"}
        return {
            "name": "Liquor Sto'",
            "artist": "EARTHGANG",
            "uri": "spotify:track:4cOdK2wGLETKBW3PvgPWqT",
            "source": "spotify",
        }

    class _Result:
        detail = "PUT /me/player/play was accepted"
        state = None

    class _Client:
        def __init__(self, token: str) -> None:
            self.token = token

        def play_uri(self, uri, **kwargs):  # noqa: ANN001, ANN003, ANN201
            played["uri"] = uri
            return _Result()

    monkeypatch.setattr(
        "spotify_ai.ai.handlers.playback_handler.owner_access", fake_access
    )
    monkeypatch.setattr(
        "spotify_ai.ai.handlers.playback_handler.resolve_track_uri", fake_resolve
    )
    monkeypatch.setattr(
        "spotify_ai.ai.handlers.playback_handler.ConnectPlaybackClient", _Client
    )

    result = anyio.run(handler.execute, {"question": "Play Liquor Sto' by EARTHGANG"})
    assert played["uri"] == "spotify:track:4cOdK2wGLETKBW3PvgPWqT"
    assert result.artifact["ok"] is True


def test_quote_normalization_handles_curly_apostrophes_and_backticks() -> None:
    from spotify_ai.ai.handlers.search_handler import (
        normalize_quotes as search_norm,
    )
    from spotify_ai.ai.handlers.search_handler import (
        strip_quotes as search_strip,
    )
    from spotify_ai.services.playlist_creation import normalize_quotes, strip_quotes

    examples = [
        ("Liquor Sto'", "Liquor Sto'"),
        ("Liquor Sto’", "Liquor Sto'"),
        ("Liquor Sto`", "Liquor Sto'"),
        ("“Rock On”", '"Rock On"'),
        ("‘Hello’", "'Hello'"),
    ]
    for raw, expected in examples:
        assert normalize_quotes(raw) == expected
        assert search_norm(raw) == expected

    for raw, expected_stripped in [
        ("Liquor Sto'", "liquor sto"),
        ("Liquor Sto’", "liquor sto"),
        ("`Don't Stop`", "dont stop"),
    ]:
        assert strip_quotes(raw) == expected_stripped
        assert search_strip(raw) == expected_stripped


@pytest.mark.anyio
async def test_resolve_one_fuzzy_fallback_resolves_apostrophes() -> None:
    from unittest.mock import AsyncMock, MagicMock

    from spotify_ai.services.playlist_creation import _resolve_one

    db = MagicMock()
    # First exact query returns empty, second fuzzy query returns row
    first_result = MagicMock()
    first_result.fetchall.return_value = []

    second_result = MagicMock()
    match_row = MagicMock()
    match_row.uri = "spotify:track:4cOdK2wGLETKBW3PvgPWqT"
    second_result.fetchall.return_value = [match_row]

    db.execute = AsyncMock(side_effect=[first_result, second_result])

    row = {"name": "Liquor Sto'", "artist": "EARTHGANG"}
    resolved = await _resolve_one(row, db, spotify=None)
    assert resolved["uri"] == "spotify:track:4cOdK2wGLETKBW3PvgPWqT"
    assert resolved["source"] == "catalogue"
    assert db.execute.call_count == 2

