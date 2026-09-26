"""Tests for AgenticRecommender — multi-agent playlist curation."""

from unittest.mock import AsyncMock, MagicMock

from spotify_ai.ai.handlers import HandlerResult, Intent
from spotify_ai.ai.handlers.agentic_recommender import AgenticRecommender


class TestAgenticRecommender:
    """Verify AgenticRecommender runs two-stage agent debate."""

    def test_execute_returns_handler_result(self):
        handler = AgenticRecommender(llm=MagicMock())

        # Mock Agent 1 to return a mood profile
        handler._run_proposer = AsyncMock(
            return_value={
                "energy_range": [0.2, 0.6],
                "valence_range": [0.3, 0.8],
                "acousticness_range": [0.3, 1.0],
                "target_count": 10,
            }
        )
        # Mock DB query for candidate tracks
        handler._fetch_candidates = AsyncMock(
            return_value=[
                {
                    "track_name": "Track A",
                    "artist_name": "Artist A",
                    "energy": 0.4,
                    "valence": 0.6,
                    "acousticness": 0.7,
                    "skip_ratio": 0.1,
                    "play_count": 5,
                    "in_last_50": False,
                    "spotify_uri": "spotify:track:a",
                },
                {
                    "track_name": "Track B",
                    "artist_name": "Artist B",
                    "energy": 0.3,
                    "valence": 0.5,
                    "acousticness": 0.8,
                    "skip_ratio": 0.4,
                    "play_count": 3,
                    "in_last_50": True,
                    "spotify_uri": "spotify:track:b",
                },
            ]
        )
        # Mock Agent 2 to approve subset
        handler._run_critic = AsyncMock(
            return_value=[
                {
                    "track_name": "Track A",
                    "artist_name": "Artist A",
                    "reason": "Perfect dinner party vibe with low skip rate",
                }
            ]
        )

        async def run():
            result = await handler.execute(
                {"question": "build a 2-hour dinner party playlist"}
            )
            assert isinstance(result, HandlerResult)
            assert result.intent == Intent.AGENTIC_RECOMMEND
            assert "playlist" in result.context
            assert len(result.context["playlist"]) == 1

        import asyncio

        asyncio.run(run())

    def test_return_empty_playlist_on_no_candidates(self):
        handler = AgenticRecommender(llm=MagicMock())
        handler._run_proposer = AsyncMock(
            return_value={
                "energy_range": [0.0, 1.0],
                "valence_range": [0.0, 1.0],
                "acousticness_range": [0.0, 1.0],
                "target_count": 5,
            }
        )
        handler._fetch_candidates = AsyncMock(return_value=[])

        async def run():
            result = await handler.execute({"question": "playlist"})
            assert result.intent == Intent.AGENTIC_RECOMMEND
            assert len(result.context["playlist"]) == 0
            assert "message" in result.context

        import asyncio

        asyncio.run(run())

    def test_passes_question_as_session_id_default(self):
        """When no session_id in params, handler should still work."""
        handler = AgenticRecommender(llm=MagicMock())
        handler._run_proposer = AsyncMock(
            return_value={
                "energy_range": [0.0, 0.5],
                "valence_range": [0.0, 0.5],
                "acousticness_range": [0.0, 0.5],
                "target_count": 3,
            }
        )
        handler._fetch_candidates = AsyncMock(return_value=[])
        handler._run_critic = AsyncMock(return_value=[])

        async def run():
            result = await handler.execute({"question": "chill vibes"})
            assert result.intent == Intent.AGENTIC_RECOMMEND

        import asyncio

        asyncio.run(run())


class TestAgenticRecommenderFallbacks:
    """Test JSON parsing and fallback logic in _run_proposer and _run_critic.

    These tests exercise the real JSON deserialization code paths by NOT
    mocking _run_proposer or _run_critic — only _fetch_candidates (which
    hits the real database) and self.llm.invoke are mocked.
    """

    def test_proposer_malformed_json_returns_empty_playlist(self):
        """Proposer returns non-JSON -> _run_proposer catches error and
        returns default ranges -> fetch_candidates returns empty
        (no matched tracks in such scenario) -> empty playlist returned."""
        mock_llm = AsyncMock()
        mock_llm.invoke = AsyncMock(return_value="not json")
        handler = AgenticRecommender(llm=mock_llm)
        handler._fetch_candidates = AsyncMock(return_value=[])

        async def run():
            result = await handler.execute({"question": "build a playlist"})
            assert result.intent == Intent.AGENTIC_RECOMMEND
            assert len(result.context["playlist"]) == 0
            assert "message" in result.context

        import asyncio

        asyncio.run(run())

    def test_critic_malformed_json_falls_back_to_sorted_candidates(self):
        """Critic returns non-JSON -> _run_critic catches error and
        falls back to candidates sorted by skip_ratio ascending, with
        the prescribed keys."""
        mock_llm = AsyncMock()
        mock_llm.invoke = AsyncMock(
            side_effect=[
                # First call: proposer returns valid JSON
                '{"energy_range": [0.6, 0.9], "valence_range": [0.4, 0.7],'
                ' "acousticness_range": [0.0, 0.3], "target_count": 8,'
                ' "vibe_description": "upbeat"}',
                # Second call: critic returns non-JSON (triggers fallback)
                "not json",
            ]
        )
        handler = AgenticRecommender(llm=mock_llm)
        handler._fetch_candidates = AsyncMock(
            return_value=[
                {
                    "track_name": "Track A",
                    "artist_name": "Artist A",
                    "spotify_uri": "spotify:track:a",
                    "skip_ratio": 0.1,
                    "energy": 0.8,
                    "valence": 0.6,
                    "acousticness": 0.1,
                    "play_count": 5,
                    "in_last_50": False,
                },
                {
                    "track_name": "Track B",
                    "artist_name": "Artist B",
                    "spotify_uri": "spotify:track:b",
                    "skip_ratio": 0.4,
                    "energy": 0.7,
                    "valence": 0.5,
                    "acousticness": 0.2,
                    "play_count": 3,
                    "in_last_50": True,
                },
            ]
        )

        async def run():
            result = await handler.execute({"question": "upbeat playlist"})
            assert result.intent == Intent.AGENTIC_RECOMMEND
            playlist = result.context["playlist"]
            assert len(playlist) == 2  # sorted within target_count range
            # Fallback sorts by skip_ratio ascending -> Track A first
            assert playlist[0]["track_name"] == "Track A"
            assert playlist[1]["track_name"] == "Track B"
            # Fallback items have the correct keys
            for item in playlist:
                assert "track_name" in item
                assert "artist_name" in item
                assert "spotify_uri" in item
                assert "reason" in item

        import asyncio

        asyncio.run(run())

    def test_critic_non_list_json_returns_empty_playlist(self):
        """Critic returns valid JSON but not a list -> _run_critic
        returns []."""
        mock_llm = AsyncMock()
        mock_llm.invoke = AsyncMock(
            side_effect=[
                # First call: proposer returns valid JSON
                '{"energy_range": [0.0, 1.0], "valence_range": [0.0, 1.0],'
                ' "acousticness_range": [0.0, 1.0], "target_count": 10,'
                ' "vibe_description": "any"}',
                # Second call: critic returns non-list
                '{"not": "a list"}',
            ]
        )
        handler = AgenticRecommender(llm=mock_llm)
        handler._fetch_candidates = AsyncMock(
            return_value=[
                {
                    "track_name": "Track A",
                    "artist_name": "Artist A",
                    "spotify_uri": "spotify:track:a",
                    "skip_ratio": 0.1,
                    "energy": 0.5,
                    "valence": 0.5,
                    "acousticness": 0.5,
                    "play_count": 5,
                    "in_last_50": False,
                },
            ]
        )

        async def run():
            result = await handler.execute({"question": "test"})
            assert result.intent == Intent.AGENTIC_RECOMMEND
            assert len(result.context["playlist"]) == 0

        import asyncio

        asyncio.run(run())

    def test_proposer_empty_dict_json_uses_defaults(self):
        """Proposer returns '{}' (valid JSON but missing all keys) ->
        _run_proposer uses .get() defaults (broad ranges, target_count=10)."""
        mock_llm = AsyncMock()
        mock_llm.invoke = AsyncMock(
            side_effect=[
                "{}",  # proposer returns empty dict
                # critic returns valid list
                '[{"track_name": "Track A", "artist_name": "Artist A",'
                ' "spotify_uri": "spotify:track:a",'
                ' "reason": "good track", "playlist_position": 1}]',
            ]
        )
        handler = AgenticRecommender(llm=mock_llm)
        handler._fetch_candidates = AsyncMock(
            return_value=[
                {
                    "track_name": "Track A",
                    "artist_name": "Artist A",
                    "spotify_uri": "spotify:track:a",
                    "skip_ratio": 0.1,
                    "energy": 0.5,
                    "valence": 0.5,
                    "acousticness": 0.5,
                    "play_count": 5,
                    "in_last_50": False,
                },
            ]
        )

        async def run():
            result = await handler.execute({"question": "test"})
            assert result.intent == Intent.AGENTIC_RECOMMEND
            # Flow completes successfully despite empty proposer response
            assert len(result.context["playlist"]) == 1
            assert result.context.get("vibe", "") == ""

        import asyncio

        asyncio.run(run())
