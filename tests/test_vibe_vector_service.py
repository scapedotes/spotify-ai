"""Tests for VibeVectorService — LLM-generated semantic vibe embeddings."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from spotify_ai.enrichment.vibe_vector_service import (
    VibeVectorService,
    _parse_vector,
)


class TestParseVector:
    """Verify _parse_vector parses and validates 128-dim arrays."""

    def test_valid_vector(self) -> None:
        vec = [0.1] * 128
        result = _parse_vector(json.dumps(vec))
        assert len(result) == 128
        assert all(isinstance(v, float) for v in result)

    def test_valid_vector_with_integers(self) -> None:
        vec = [1] * 128
        result = _parse_vector(json.dumps(vec))
        assert len(result) == 128
        assert all(isinstance(v, float) for v in result)

    def test_too_short_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="128"):
            _parse_vector(json.dumps([0.1] * 10))

    def test_too_long_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="128"):
            _parse_vector(json.dumps([0.1] * 200))

    def test_not_a_list_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="JSON array"):
            _parse_vector('{"key": "value"}')

    def test_not_json_raises_decode_error(self) -> None:
        with pytest.raises(json.JSONDecodeError):
            _parse_vector("not json")

    def test_empty_array_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="128"):
            _parse_vector("[]")


class TestVibeVectorService:
    """Verify VibeVectorService enriches tracks with vibe vectors."""

    def test_init_defaults(self) -> None:
        svc = VibeVectorService(settings=None, llm=None)
        assert svc._llm is not None
        assert svc.settings is not None

    def test_init_custom_llm(self) -> None:
        mock_llm = MagicMock()
        svc = VibeVectorService(llm=mock_llm)
        assert svc._llm is mock_llm

    def test_enrich_track_returns_vector_on_success(self) -> None:
        mock_llm = MagicMock()
        expected_vec = [0.05 * i for i in range(128)]
        mock_llm.invoke = AsyncMock(return_value=json.dumps(expected_vec))
        svc = VibeVectorService(llm=mock_llm)

        mock_session = AsyncMock()

        async def run():
            result = await svc.enrich_track(
                track_id=1,
                track_name="Bohemian Rhapsody",
                artist_name="Queen",
                session=mock_session,
            )
            assert result is not None
            assert len(result) == 128
            assert result == expected_vec
            # Verify upsert was called
            mock_session.execute.assert_awaited_once()
            mock_session.commit.assert_awaited_once()

        import asyncio

        asyncio.run(run())

    def test_enrich_track_returns_none_on_llm_failure(self) -> None:
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(side_effect=Exception("LLM error"))
        svc = VibeVectorService(llm=mock_llm)

        mock_session = AsyncMock()

        async def run():
            result = await svc.enrich_track(
                track_id=1,
                track_name="Test Track",
                artist_name="Test Artist",
                session=mock_session,
            )
            assert result is None

        import asyncio

        asyncio.run(run())

    def test_enrich_track_returns_none_on_parse_failure(self) -> None:
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value="not valid json")
        svc = VibeVectorService(llm=mock_llm)

        mock_session = AsyncMock()

        async def run():
            result = await svc.enrich_track(
                track_id=1,
                track_name="Test",
                artist_name="Artist",
                session=mock_session,
            )
            assert result is None

        import asyncio

        asyncio.run(run())

    def test_enrich_track_with_lyrics_includes_lyrics_in_prompt(self) -> None:
        mock_llm = MagicMock()
        expected_vec = [0.1] * 128
        mock_llm.invoke = AsyncMock(return_value=json.dumps(expected_vec))
        svc = VibeVectorService(llm=mock_llm)

        mock_session = AsyncMock()

        async def run():
            result = await svc.enrich_track_with_lyrics(
                track_id=1,
                track_name="Test Track",
                artist_name="Test Artist",
                lyrics="These are the lyrics to the song",
                session=mock_session,
            )
            assert result is not None
            assert len(result) == 128
            # Verify invoke was called with lyrics in the user message
            kwargs = mock_llm.invoke.call_args.kwargs
            messages = kwargs.get("messages", [])
            assert any("Lyrics" in m.get("content", "") for m in messages)

        import asyncio

        asyncio.run(run())

    def test_enrich_track_with_lyrics_truncates_long_lyrics(self) -> None:
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value=json.dumps([0.1] * 128))
        svc = VibeVectorService(llm=mock_llm)

        mock_session = AsyncMock()
        long_lyrics = "x" * 10000

        async def run():
            result = await svc.enrich_track_with_lyrics(
                track_id=1,
                track_name="Test",
                artist_name="Artist",
                lyrics=long_lyrics,
                session=mock_session,
            )
            assert result is not None

        import asyncio

        asyncio.run(run())

    def test_enrich_track_with_lyrics_returns_none_on_llm_failure(self) -> None:
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(side_effect=Exception("LLM error"))
        svc = VibeVectorService(llm=mock_llm)

        mock_session = AsyncMock()

        async def run():
            result = await svc.enrich_track_with_lyrics(
                track_id=1,
                track_name="Test",
                artist_name="Artist",
                lyrics="Some lyrics",
                session=mock_session,
            )
            assert result is None

        import asyncio

        asyncio.run(run())
