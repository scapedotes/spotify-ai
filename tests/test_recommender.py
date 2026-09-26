"""Tests for HybridRecommender -- pgvector + LLM re-rank engine."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from spotify_ai.ai.recommender import HybridRecommender


class TestHybridRecommender:
    """Verify HybridRecommender initialization and response parsing."""

    def test_init_creates_default_llm(self) -> None:
        recommender = HybridRecommender(llm=None)
        assert recommender.llm is not None

    def test_init_accepts_custom_llm(self) -> None:
        mock_llm = MagicMock()
        recommender = HybridRecommender(llm=mock_llm)
        assert recommender.llm is mock_llm

    def test_parse_json_response_valid(self) -> None:
        expected = [
            {
                "track_name": "Song A",
                "artist_name": "Artist A",
                "reason": "Great match",
            },
            {"track_name": "Song B", "artist_name": "Artist B", "reason": "Good vibe"},
        ]
        result = HybridRecommender._parse_json_response(json.dumps(expected))
        assert result == expected

    def test_parse_json_response_markdown_fences(self) -> None:
        raw = """```json
        [{"track_name": "Song A", "artist_name": "Artist A", "reason": "Great"}]
        ```"""
        result = HybridRecommender._parse_json_response(raw)
        assert result is not None
        assert len(result) == 1
        assert result[0]["track_name"] == "Song A"

    def test_parse_json_response_empty_array(self) -> None:
        result = HybridRecommender._parse_json_response("[]")
        assert result == []

    def test_parse_json_response_no_array_returns_none(self) -> None:
        result = HybridRecommender._parse_json_response('{"key": "value"}')
        assert result is None

    def test_parse_json_response_non_json_returns_none(self) -> None:
        result = HybridRecommender._parse_json_response("not json at all")
        assert result is None

    def test_parse_json_response_empty_string_returns_none(self) -> None:
        result = HybridRecommender._parse_json_response("")
        assert result is None

    def test_parse_json_response_object_not_list_returns_none(self) -> None:
        result = HybridRecommender._parse_json_response('{"a": 1}')
        assert result is None

    def test_parse_json_response_nested_array_extracts_first(self) -> None:
        raw = 'Some text before [{"track_name": "A"}] and after'
        result = HybridRecommender._parse_json_response(raw)
        assert result is not None
        assert result[0]["track_name"] == "A"

    def test_recommend_value_error_on_missing_track(self) -> None:
        """recommend() should raise ValueError when get_vector returns None."""
        recommender = HybridRecommender(llm=MagicMock())

        async def run():
            with (
                patch.object(recommender, "_get_vector", return_value=None),
            ):
                with pytest.raises(ValueError, match="not found"):
                    await recommender.recommend("spotify:track:missing")

        import asyncio

        asyncio.run(run())

    def test_recommend_empty_candidates_returns_empty_list(self) -> None:
        """When _find_similar returns empty, recommend() returns []."""
        mock_llm = MagicMock()
        recommender = HybridRecommender(llm=mock_llm)

        async def run():
            with (
                patch.object(recommender, "_get_vector", return_value=[0.1] * 12),
                patch.object(
                    recommender,
                    "_get_track_metadata",
                    return_value={"name": "Ref", "artist_name": "Artist"},
                ),
                patch.object(recommender, "_find_similar", return_value=[]),
            ):
                result = await recommender.recommend("spotify:track:abc")
                assert result == []

        import asyncio

        asyncio.run(run())

    def test_recommend_falls_back_to_pgvector_on_llm_failure(self) -> None:
        """When LLM response cannot be parsed, fallback to pgvector ranking."""
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value="bad response")
        recommender = HybridRecommender(llm=mock_llm)

        candidates = [
            {
                "track_name": "Track A",
                "artist_name": "Artist A",
                "play_count": 10,
                "similarity": 0.95,
            },
            {
                "track_name": "Track B",
                "artist_name": "Artist B",
                "play_count": 5,
                "similarity": 0.85,
            },
        ]

        async def run():
            with (
                patch.object(recommender, "_get_vector", return_value=[0.1] * 12),
                patch.object(
                    recommender,
                    "_get_track_metadata",
                    return_value={"name": "Ref", "artist_name": "Artist"},
                ),
                patch.object(recommender, "_find_similar", return_value=candidates),
            ):
                result = await recommender.recommend("spotify:track:abc", top_n=1)
                assert len(result) == 1
                assert result[0]["track_name"] == "Track A"
                assert (
                    result[0]["reason"]
                    == f"Audio similarity: {candidates[0]['similarity'] * 100:.1f}%"
                )

        import asyncio

        asyncio.run(run())
