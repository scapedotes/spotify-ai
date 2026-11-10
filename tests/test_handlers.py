"""Tests for individual tool handlers."""

from unittest.mock import AsyncMock, MagicMock, patch

from spotify_ai.ai.handlers import HandlerResult, Intent, IntentResult
from spotify_ai.ai.handlers.recommend_handler import RecommendHandler
from spotify_ai.ai.handlers.sql_handler import SQLQueryHandler


class TestSQLQueryHandler:
    """Verify SQLQueryHandler delegates to NaturalLanguageQueryEngine."""

    def test_execute_returns_handler_result(self):
        handler = SQLQueryHandler(llm=MagicMock())

        result = None

        async def run():
            nonlocal result
            result = await handler.execute({"question": "test query"})

        import asyncio

        asyncio.run(run())
        assert isinstance(result, HandlerResult)
        assert result.intent == Intent.QUERY_DB

    def test_intent_is_query_db(self):
        handler = SQLQueryHandler(llm=MagicMock())

        async def run():
            result = await handler.execute({"question": "test"})
            assert result.intent == Intent.QUERY_DB

        import asyncio

        asyncio.run(run())


class TestRecommendHandler:
    """Verify RecommendHandler resolves tracks and delegates to HybridRecommender."""

    @patch(
        "spotify_ai.ai.handlers.recommend_handler.compute_tolerance",
        new_callable=AsyncMock,
    )
    def test_execute_returns_handler_result(self, mock_tolerance):
        mock_tolerance.return_value = (1.0, {"tolerance": 1.0})
        handler = RecommendHandler(llm=MagicMock())
        handler._resolve_track = AsyncMock(return_value="spotify:track:test")
        handler._recommender.recommend = AsyncMock(
            return_value=[{"track_name": "test track", "artist_name": "test artist"}]
        )

        async def run():
            result = await handler.execute({"track_name": "test track"})
            assert isinstance(result, HandlerResult)
            assert result.intent == Intent.RECOMMEND

        import asyncio

        asyncio.run(run())

    @patch(
        "spotify_ai.ai.handlers.recommend_handler.compute_tolerance",
        new_callable=AsyncMock,
    )
    def test_resolve_track_none_returns_error(self, mock_tolerance):
        mock_tolerance.return_value = (1.0, {"tolerance": 1.0})
        handler = RecommendHandler(llm=MagicMock())
        handler._resolve_track = AsyncMock(return_value=None)

        async def run():
            result = await handler.execute({"track_name": "nonexistent"})
            assert "error" in result.context
            assert (
                "not found" in result.context["error"].lower()
                or "nonexistent" in result.context["error"]
            )

        import asyncio

        asyncio.run(run())

    @patch(
        "spotify_ai.ai.handlers.recommend_handler.compute_tolerance",
        new_callable=AsyncMock,
    )
    def test_intent_is_recommend(self, mock_tolerance):
        mock_tolerance.return_value = (1.0, {"tolerance": 1.0})
        handler = RecommendHandler(llm=MagicMock())
        handler._resolve_track = AsyncMock(return_value="spotify:track:test")
        handler._recommender.recommend = AsyncMock(
            return_value=[{"track_name": "test track", "artist_name": "test artist"}]
        )

        async def run():
            result = await handler.execute({"track_name": "test"})
            assert result.intent == Intent.RECOMMEND

        import asyncio

        asyncio.run(run())

    @patch(
        "spotify_ai.ai.handlers.recommend_handler.compute_tolerance",
        new_callable=AsyncMock,
    )
    def test_tolerance_included_in_context(self, mock_tolerance):
        mock_tolerance.return_value = (0.75, {"tolerance": 0.75, "skip_rate": 0.5})
        handler = RecommendHandler(llm=MagicMock())
        handler._resolve_track = AsyncMock(return_value="spotify:track:test")
        handler._recommender.recommend = AsyncMock(
            return_value=[{"track_name": "test track", "artist_name": "test artist"}]
        )

        async def run():
            result = await handler.execute({"track_name": "test track"})
            assert result.context["tolerance"] == 0.75
            assert result.context["tolerance_debug"]["skip_rate"] == 0.5

        import asyncio

        asyncio.run(run())


class TestArtistSearchHandler:
    """Verify ArtistSearchHandler returns correct HandlerResult structure."""

    def test_execute_returns_handler_result(self):
        from spotify_ai.ai.handlers.search_handler import ArtistSearchHandler

        handler = ArtistSearchHandler(llm=MagicMock())
        handler._search_artists = AsyncMock(
            return_value=[{"id": 1, "name": "Radiohead"}]
        )
        handler._search_tracks = AsyncMock(return_value=[{"id": 1, "name": "Creep"}])

        async def run():
            result = await handler.execute({"query": "Radiohead"})
            assert isinstance(result, HandlerResult)
            assert result.intent == Intent.SEARCH_ARTIST

        import asyncio

        asyncio.run(run())

    def test_intent_is_search_artist(self):
        from spotify_ai.ai.handlers.search_handler import ArtistSearchHandler

        handler = ArtistSearchHandler(llm=MagicMock())
        handler._search_artists = AsyncMock(return_value=[])
        handler._search_tracks = AsyncMock(return_value=[])

        async def run():
            result = await handler.execute({"query": "test"})
            assert result.intent == Intent.SEARCH_ARTIST

        import asyncio

        asyncio.run(run())


class TestLyricsSearchHandler:
    """Verify LyricsSearchHandler returns correct HandlerResult structure."""

    def test_execute_returns_handler_result(self):
        from spotify_ai.ai.handlers.lyrics_search_handler import LyricsSearchHandler

        handler = LyricsSearchHandler(llm=MagicMock())
        handler._find_track = AsyncMock(
            return_value={"track_name": "Hotel California", "artist_name": "Eagles"}
        )

        async def run():
            result = await handler.execute({"query": "Hotel California"})
            assert isinstance(result, HandlerResult)
            assert result.intent == Intent.SEARCH_LYRICS

        import asyncio

        asyncio.run(run())

    def test_intent_is_search_lyrics(self):
        from spotify_ai.ai.handlers.lyrics_search_handler import LyricsSearchHandler

        handler = LyricsSearchHandler(llm=MagicMock())
        handler._find_track = AsyncMock(return_value=None)

        async def run():
            result = await handler.execute({"query": "test"})
            assert result.intent == Intent.SEARCH_LYRICS

        import asyncio

        asyncio.run(run())


class TestNostalgiaHandler:
    """Verify NostalgiaHandler returns correct HandlerResult structure."""

    def test_execute_returns_handler_result(self):
        from spotify_ai.ai.handlers.nostalgia_handler import NostalgiaHandler

        handler = NostalgiaHandler(llm=MagicMock())
        handler._query_period = AsyncMock(
            return_value=[{"day": "2020-06-15", "track_name": "Bohemian Rhapsody"}]
        )

        async def run():
            result = await handler.execute(
                {"question": "What was I listening to in 2020?"}
            )
            assert isinstance(result, HandlerResult)
            assert result.intent == Intent.NOSTALGIA

        import asyncio

        asyncio.run(run())

    def test_intent_is_nostalgia(self):
        from spotify_ai.ai.handlers.nostalgia_handler import NostalgiaHandler

        handler = NostalgiaHandler(llm=MagicMock())
        handler._query_period = AsyncMock(return_value=[])

        async def run():
            result = await handler.execute({"question": "test"})
            assert result.intent == Intent.NOSTALGIA

        import asyncio

        asyncio.run(run())


class TestGapAnalysisHandler:
    """Verify GapAnalysisHandler returns correct HandlerResult structure."""

    def test_execute_returns_handler_result(self):
        from spotify_ai.ai.handlers.gap_handler import GapAnalysisHandler

        handler = GapAnalysisHandler(llm=MagicMock())
        handler._find_unfinished_albums = AsyncMock(
            return_value=[{"album_name": "In Rainbows", "played_tracks": 3}]
        )
        handler._find_one_hit_artists = AsyncMock(
            return_value=[{"artist_name": "Gotye", "played_tracks": 1}]
        )

        async def run():
            result = await handler.execute({"question": "Which albums have gaps?"})
            assert isinstance(result, HandlerResult)
            assert result.intent == Intent.GAP_ANALYSIS

        import asyncio

        asyncio.run(run())

    def test_intent_is_gap_analysis(self):
        from spotify_ai.ai.handlers.gap_handler import GapAnalysisHandler

        handler = GapAnalysisHandler(llm=MagicMock())
        handler._find_unfinished_albums = AsyncMock(return_value=[])
        handler._find_one_hit_artists = AsyncMock(return_value=[])

        async def run():
            result = await handler.execute({"question": "test"})
            assert result.intent == Intent.GAP_ANALYSIS

        import asyncio

        asyncio.run(run())


class TestWebSearchHandler:
    """Verify WebSearchHandler returns correct structure."""

    def test_execute_returns_handler_result(self):
        from spotify_ai.ai.handlers.web_search_handler import WebSearchHandler

        handler = WebSearchHandler(llm=MagicMock())

        async def run():
            result = await handler.execute({"query": "latest album reviews"})
            assert isinstance(result, HandlerResult)
            assert result.intent == Intent.SEARCH_WEB

        import asyncio

        asyncio.run(run())

    def test_includes_tool_call(self):
        from spotify_ai.ai.handlers.web_search_handler import WebSearchHandler

        handler = WebSearchHandler(llm=MagicMock())

        async def run():
            result = await handler.execute({"query": "test"})
            assert result.tool_calls is not None
            assert len(result.tool_calls) > 0

        import asyncio

        asyncio.run(run())


class TestMemoryHandler:
    """Verify MemoryHandler handles store and recall."""

    def test_execute_store_returns_handler_result(self):
        from spotify_ai.ai.handlers.memory_handler import MemoryHandler

        handler = MemoryHandler(llm=MagicMock())
        handler._store = AsyncMock(
            return_value=HandlerResult(
                intent=Intent.STORE_MEMORY,
                context={
                    "action": "stored",
                    "content": "I like jazz",
                    "memory_type": "observation",
                },
                memory_entries=[
                    {"action": "stored", "type": "observation", "text": "I like jazz"}
                ],
            )
        )

        async def run():
            result = await handler.execute(
                {"_intent": "store_memory", "content": "I like jazz"}
            )
            assert isinstance(result, HandlerResult)
            assert result.intent == Intent.STORE_MEMORY

        import asyncio

        asyncio.run(run())

    def test_execute_recall_returns_handler_result(self):
        from spotify_ai.ai.handlers.memory_handler import MemoryHandler

        handler = MemoryHandler(llm=MagicMock())
        handler._recall = AsyncMock(
            return_value=HandlerResult(
                intent=Intent.RECALL_MEMORY,
                context={"action": "recalled", "memories": []},
                memory_entries=[],
            )
        )

        async def run():
            result = await handler.execute(
                {"_intent": "recall_memory", "question": "What do you know?"}
            )
            assert isinstance(result, HandlerResult)
            assert result.intent == Intent.RECALL_MEMORY

        import asyncio

        asyncio.run(run())

    def test_store_includes_memory_entries(self):
        from spotify_ai.ai.handlers.memory_handler import MemoryHandler

        handler = MemoryHandler(llm=MagicMock())
        handler._store = AsyncMock(
            return_value=HandlerResult(
                intent=Intent.STORE_MEMORY,
                context={
                    "action": "stored",
                    "content": "test",
                    "memory_type": "observation",
                },
                memory_entries=[
                    {"action": "stored", "type": "observation", "text": "test"}
                ],
            )
        )

        async def run():
            result = await handler.execute(
                {"_intent": "store_memory", "content": "test"}
            )
            assert result.memory_entries is not None

        import asyncio

        asyncio.run(run())

    @patch("spotify_ai.ai.handlers.memory_handler.score_memory_text")
    @patch("spotify_ai.ai.handlers.memory_handler.async_session_factory")
    def test_store_computes_sentiment(
        self, mock_session_factory: MagicMock, mock_scorer: MagicMock
    ):
        """Verify _store computes sentiment score and mood tag."""
        from spotify_ai.ai.handlers.memory_handler import MemoryHandler

        mock_scorer.return_value = (0.85, "happy")
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock()
        mock_session.__aenter__.return_value.commit = AsyncMock()
        mock_session_factory.return_value = mock_session

        handler = MemoryHandler(llm=MagicMock())

        async def run():
            result = await handler._store(
                {
                    "content": "User loves jazz",
                    "session_id": "s1",
                    "memory_type": "preference",
                }
            )
            assert result.context["sentiment_score"] == 0.85
            assert result.context["mood_tag"] == "happy"
            assert result.context["action"] == "stored"
            assert result.memory_entries[0]["sentiment_score"] == 0.85
            assert result.memory_entries[0]["mood_tag"] == "happy"
            mock_scorer.assert_called_once_with("User loves jazz")

        import asyncio

        asyncio.run(run())

    @patch("spotify_ai.ai.handlers.memory_handler.score_memory_text")
    @patch("spotify_ai.ai.handlers.memory_handler.async_session_factory")
    def test_store_empty_content_returns_neutral_sentiment(
        self, mock_session_factory: MagicMock, mock_scorer: MagicMock
    ):
        """Empty content should produce neutral sentiment."""
        from spotify_ai.ai.handlers.memory_handler import MemoryHandler

        mock_scorer.return_value = (0.5, "neutral")
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock()
        mock_session.__aenter__.return_value.commit = AsyncMock()
        mock_session_factory.return_value = mock_session

        handler = MemoryHandler(llm=MagicMock())

        async def run():
            result = await handler._store({"content": ""})
            assert result.context["sentiment_score"] == 0.5
            assert result.context["mood_tag"] == "neutral"
            mock_scorer.assert_called_once_with("")

        import asyncio

        asyncio.run(run())


class TestAgenticRecommenderRouting:
    """Verify AgenticRecommender is reachable via the Router."""

    def test_router_dispatches_agentic_recommend(self):
        from spotify_ai.ai.handlers.agentic_recommender import AgenticRecommender
        from spotify_ai.ai.router import _INTENT_TO_HANDLER

        assert Intent.AGENTIC_RECOMMEND in _INTENT_TO_HANDLER
        assert _INTENT_TO_HANDLER[Intent.AGENTIC_RECOMMEND] is AgenticRecommender

    def test_intent_classifier_matches_playlist_keywords(self):
        """S3 · "build … playlist" is now a *write*, not a recommendation.

        The roadmap's tool list names ``create_spotify_playlist`` for exactly this
        phrasing, and a phrase rule outranks the read-only intent that used to
        swallow it.  A playlist *question* still lands on the recommender — the
        next test in this class pins that the ordering is deliberate.
        """
        from spotify_ai.ai.intent_classifier import IntentClassifier

        classifier = IntentClassifier()

        async def run():
            written = await classifier.classify("Build a dinner party playlist")
            assert written.intent == Intent.CREATE_PLAYLIST
            assert written.params["name"]
            asked = await classifier.classify("playlist ideas for a dinner party")
            assert asked.intent == Intent.AGENTIC_RECOMMEND

        import asyncio

        asyncio.run(run())

    def test_recommend_intent_still_reachable(self):
        """A 'recommend' query without playlist keywords should still
        match RECOMMEND (not AGENTIC_RECOMMEND), confirming the keyword
        ordering is intentional."""
        from spotify_ai.ai.intent_classifier import IntentClassifier

        classifier = IntentClassifier()

        async def run():
            result = await classifier.classify(
                "recommend songs similar to Hotel California"
            )
            assert result.intent == Intent.RECOMMEND

        import asyncio

        asyncio.run(run())

    @patch(
        "spotify_ai.ai.handlers.agentic_recommender.AgenticRecommender.execute",
        new_callable=AsyncMock,
    )
    def test_router_route_dispatches_agentic_recommend(self, mock_execute):
        """Router.route() dispatches AGENTIC_RECOMMEND intents to
        AgenticRecommender and returns a HandlerResult with the
        matching intent."""
        from spotify_ai.ai.router import Router

        mock_execute.return_value = HandlerResult(
            intent=Intent.AGENTIC_RECOMMEND,
            context={"playlist": [], "vibe": "upbeat"},
        )
        router = Router(llm=MagicMock())
        router.classifier.classify = AsyncMock(
            return_value=IntentResult(
                intent=Intent.AGENTIC_RECOMMEND,
                confidence=0.7,
                params={"question": "Build a dinner party playlist"},
            )
        )

        async def run():
            _intent_result, handler_result = await router.route(
                "Build a dinner party playlist"
            )
            assert handler_result.intent == Intent.AGENTIC_RECOMMEND
            assert isinstance(handler_result, HandlerResult)

        import asyncio

        asyncio.run(run())


class TestFallbackHandler:
    """Verify FallbackHandler handles unknown intents."""

    def test_execute_returns_handler_result(self):
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value="Hello!")
        from spotify_ai.ai.handlers.fallback_handler import FallbackHandler

        handler = FallbackHandler(llm=mock_llm)

        async def run():
            result = await handler.execute({"question": "Hello!"})
            assert isinstance(result, HandlerResult)
            assert result.intent == Intent.UNKNOWN

        import asyncio

        asyncio.run(run())

    def test_uses_llm_for_response(self):
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value="Hi there!")
        from spotify_ai.ai.handlers.fallback_handler import FallbackHandler

        handler = FallbackHandler(llm=mock_llm)

        async def run():
            result = await handler.execute({"question": "Hello!"})
            assert "response" in result.context
            assert result.context["response"] == "Hi there!"

        import asyncio

        asyncio.run(run())

    def test_sets_answer_to_avoid_redundant_llm_call(self):
        """FallbackHandler should set ``answer`` so that
        ``Router.generate_response`` returns it directly
        without a second LLM call."""
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value="Hello there!")
        from spotify_ai.ai.handlers.fallback_handler import FallbackHandler

        handler = FallbackHandler(llm=mock_llm)

        async def run():
            result = await handler.execute({"question": "Hi!"})
            assert result.answer == "Hello there!"

        import asyncio

        asyncio.run(run())


class TestContextualDiscoveryHandler:
    """Verify ContextualDiscoveryHandler delegates to ScraperService."""

    def _make_result(self, **overrides: object) -> object:
        """Build a ScraperResult-like object for testing."""
        from spotify_ai.enrichment.scrapers.base import ScraperResult

        return ScraperResult(
            artists_checked=int(overrides.get("artists_checked", 10)),
            references_found=int(overrides.get("references_found", 5)),
            references_stored=int(overrides.get("references_stored", 3)),
            errors=int(overrides.get("errors", 0)),
            details=list(overrides.get("details", [])),
        )

    @patch("spotify_ai.ai.handlers.contextual_discovery_handler.ScraperService")
    @patch("spotify_ai.ai.handlers.contextual_discovery_handler.async_session_factory")
    def test_execute_returns_handler_result(
        self,
        mock_session_factory: MagicMock,
        mock_scraper_service_cls: MagicMock,
    ) -> None:
        mock_result = self._make_result()
        mock_service = MagicMock()
        mock_service.run_all = AsyncMock(return_value=mock_result)
        mock_scraper_service_cls.return_value = mock_service
        mock_session = MagicMock()
        mock_session_factory.return_value.__aenter__.return_value = mock_session

        from spotify_ai.ai.handlers.contextual_discovery_handler import (
            ContextualDiscoveryHandler,
        )

        handler = ContextualDiscoveryHandler(llm=MagicMock())

        async def run():
            result = await handler.execute({"question": "What's new in music?"})
            assert isinstance(result, HandlerResult)
            assert result.intent == Intent.DISCOVER

        import asyncio

        asyncio.run(run())

    @patch("spotify_ai.ai.handlers.contextual_discovery_handler.ScraperService")
    @patch("spotify_ai.ai.handlers.contextual_discovery_handler.async_session_factory")
    def test_context_has_discovery_fields(
        self,
        mock_session_factory: MagicMock,
        mock_scraper_service_cls: MagicMock,
    ) -> None:
        mock_result = self._make_result(
            artists_checked=15,
            references_found=8,
            details=[{"source": "pitchfork", "artist": "Radiohead"}],
        )
        mock_service = MagicMock()
        mock_service.run_all = AsyncMock(return_value=mock_result)
        mock_scraper_service_cls.return_value = mock_service
        mock_session = MagicMock()
        mock_session_factory.return_value.__aenter__.return_value = mock_session

        from spotify_ai.ai.handlers.contextual_discovery_handler import (
            ContextualDiscoveryHandler,
        )

        handler = ContextualDiscoveryHandler(llm=MagicMock())

        async def run():
            result = await handler.execute({"question": "explore new music"})
            assert result.context["artists_checked"] == 15
            assert result.context["references_found"] == 8
            assert result.context["details"] == [
                {"source": "pitchfork", "artist": "Radiohead"},
            ]

        import asyncio

        asyncio.run(run())

    @patch("spotify_ai.ai.handlers.contextual_discovery_handler.ScraperService")
    @patch("spotify_ai.ai.handlers.contextual_discovery_handler.async_session_factory")
    def test_intent_is_discover(
        self,
        mock_session_factory: MagicMock,
        mock_scraper_service_cls: MagicMock,
    ) -> None:
        mock_result = self._make_result()
        mock_service = MagicMock()
        mock_service.run_all = AsyncMock(return_value=mock_result)
        mock_scraper_service_cls.return_value = mock_service
        mock_session = MagicMock()
        mock_session_factory.return_value.__aenter__.return_value = mock_session

        from spotify_ai.ai.handlers.contextual_discovery_handler import (
            ContextualDiscoveryHandler,
        )

        handler = ContextualDiscoveryHandler(llm=MagicMock())

        async def run():
            result = await handler.execute({"question": "discover"})
            assert result.intent == Intent.DISCOVER

        import asyncio

        asyncio.run(run())

    @patch("spotify_ai.ai.handlers.contextual_discovery_handler.ScraperService")
    @patch("spotify_ai.ai.handlers.contextual_discovery_handler.async_session_factory")
    def test_passes_question_to_context(
        self,
        mock_session_factory: MagicMock,
        mock_scraper_service_cls: MagicMock,
    ) -> None:
        mock_result = self._make_result()
        mock_service = MagicMock()
        mock_service.run_all = AsyncMock(return_value=mock_result)
        mock_scraper_service_cls.return_value = mock_service
        mock_session = MagicMock()
        mock_session_factory.return_value.__aenter__.return_value = mock_session

        from spotify_ai.ai.handlers.contextual_discovery_handler import (
            ContextualDiscoveryHandler,
        )

        handler = ContextualDiscoveryHandler(llm=MagicMock())

        async def run():
            result = await handler.execute({"question": "trending now"})
            assert result.context["question"] == "trending now"

        import asyncio

        asyncio.run(run())

    @patch("spotify_ai.ai.handlers.contextual_discovery_handler.ScraperService")
    @patch("spotify_ai.ai.handlers.contextual_discovery_handler.async_session_factory")
    def test_errors_in_context(
        self,
        mock_session_factory: MagicMock,
        mock_scraper_service_cls: MagicMock,
    ) -> None:
        mock_result = self._make_result(errors=2)
        mock_service = MagicMock()
        mock_service.run_all = AsyncMock(return_value=mock_result)
        mock_scraper_service_cls.return_value = mock_service
        mock_session = MagicMock()
        mock_session_factory.return_value.__aenter__.return_value = mock_session

        from spotify_ai.ai.handlers.contextual_discovery_handler import (
            ContextualDiscoveryHandler,
        )

        handler = ContextualDiscoveryHandler(llm=MagicMock())

        async def run():
            result = await handler.execute({"question": "new releases"})
            assert result.context["errors"] == 2

        import asyncio

        asyncio.run(run())


class TestDiscoveryRouting:
    """Verify DISCOVER intent is reachable via the Router and Classifier."""

    def test_router_dispatches_discover(self):
        from spotify_ai.ai.handlers.contextual_discovery_handler import (
            ContextualDiscoveryHandler,
        )
        from spotify_ai.ai.router import _INTENT_TO_HANDLER

        assert Intent.DISCOVER in _INTENT_TO_HANDLER
        assert _INTENT_TO_HANDLER[Intent.DISCOVER] is ContextualDiscoveryHandler

    def test_intent_classifier_matches_discover_keywords(self):
        from spotify_ai.ai.intent_classifier import IntentClassifier

        classifier = IntentClassifier()

        async def run():
            result = await classifier.classify("What's new in music?")
            assert result.intent == Intent.DISCOVER

        import asyncio

        asyncio.run(run())

    def test_intent_classifier_matches_explore_keyword(self):
        from spotify_ai.ai.intent_classifier import IntentClassifier

        classifier = IntentClassifier()

        async def run():
            result = await classifier.classify("explore new artists")
            assert result.intent == Intent.DISCOVER

        import asyncio

        asyncio.run(run())

    def test_intent_classifier_matches_trending_keyword(self):
        from spotify_ai.ai.intent_classifier import IntentClassifier

        classifier = IntentClassifier()

        async def run():
            result = await classifier.classify("what's trending")
            assert result.intent == Intent.DISCOVER

        import asyncio

        asyncio.run(run())


class TestQueueCurationHandler:
    """Verify QueueCurationHandler orchestrates the queue curation pipeline."""

    def test_execute_returns_handler_result(self):
        from spotify_ai.ai.handlers.queue_curation_handler import (
            QueueCurationHandler,
        )

        handler = QueueCurationHandler(llm=MagicMock())
        handler._interpreter = AsyncMock(
            return_value={
                "vibe_description": "upbeat morning",
                "target_count": 10,
                "energy_preference": "medium",
                "valence_preference": "high",
            }
        )
        handler._gather_candidates = AsyncMock(
            return_value=[
                {
                    "track_name": "Song A",
                    "artist_name": "Artist A",
                    "spotify_uri": "spotify:track:aaa",
                }
            ]
        )
        handler._curator = AsyncMock(
            return_value=[
                {
                    "track_name": "Song A",
                    "artist_name": "Artist A",
                    "spotify_uri": "spotify:track:aaa",
                    "selection_reason": "Great fit",
                    "queue_position": 1,
                }
            ]
        )

        async def run():
            result = await handler.execute({"question": "curate a morning playlist"})
            assert isinstance(result, HandlerResult)
            assert result.intent == Intent.QUEUE_CURATE

        import asyncio

        asyncio.run(run())

    def test_context_has_curation_fields(self):
        from spotify_ai.ai.handlers.queue_curation_handler import (
            QueueCurationHandler,
        )

        handler = QueueCurationHandler(llm=MagicMock())
        handler._interpreter = AsyncMock(
            return_value={
                "vibe_description": "late night jazz",
                "target_count": 8,
                "energy_preference": "low",
                "valence_preference": "medium",
            }
        )
        handler._gather_candidates = AsyncMock(
            return_value=[
                {
                    "track_name": "Song A",
                    "artist_name": "Artist A",
                    "spotify_uri": "spotify:track:aaa",
                },
                {
                    "track_name": "Song B",
                    "artist_name": "Artist B",
                    "spotify_uri": "spotify:track:bbb",
                },
            ]
        )
        handler._curator = AsyncMock(
            return_value=[
                {
                    "track_name": "Song A",
                    "artist_name": "Artist A",
                    "spotify_uri": "spotify:track:aaa",
                    "selection_reason": "Great fit",
                    "queue_position": 1,
                }
            ]
        )

        async def run():
            result = await handler.execute({"question": "jazz for tonight"})
            assert result.context["queue"] == [
                {
                    "track_name": "Song A",
                    "artist_name": "Artist A",
                    "spotify_uri": "spotify:track:aaa",
                    "selection_reason": "Great fit",
                    "queue_position": 1,
                }
            ]
            assert result.context["vibe"] == "late night jazz"
            assert result.context["total_candidates"] == 2
            assert result.context["energy_preference"] == "low"
            assert result.context["valence_preference"] == "medium"

        import asyncio

        asyncio.run(run())

    def test_empty_request(self):
        from spotify_ai.ai.handlers.queue_curation_handler import (
            QueueCurationHandler,
        )

        handler = QueueCurationHandler(llm=MagicMock())

        async def run():
            result = await handler.execute({"question": ""})
            assert result.context["message"] == "No request provided."

        import asyncio

        asyncio.run(run())

    def test_no_candidates_returns_message(self):
        from spotify_ai.ai.handlers.queue_curation_handler import (
            QueueCurationHandler,
        )

        handler = QueueCurationHandler(llm=MagicMock())
        handler._interpreter = AsyncMock(
            return_value={
                "vibe_description": "test vibe",
                "target_count": 10,
                "energy_preference": "any",
                "valence_preference": "any",
            }
        )
        handler._gather_candidates = AsyncMock(return_value=[])

        async def run():
            result = await handler.execute({"question": "rare vibe"})
            assert (
                result.context["message"] == "No matching tracks found in your library."
            )

        import asyncio

        asyncio.run(run())

    def test_pref_to_range_static_method(self):
        from spotify_ai.ai.handlers.queue_curation_handler import (
            QueueCurationHandler,
        )

        assert QueueCurationHandler._pref_to_range("low") == [0.0, 0.4]
        assert QueueCurationHandler._pref_to_range("medium") == [0.3, 0.7]
        assert QueueCurationHandler._pref_to_range("high") == [0.6, 1.0]
        assert QueueCurationHandler._pref_to_range("any") == [0.0, 1.0]
        assert QueueCurationHandler._pref_to_range("unknown") == [0.0, 1.0]


class TestQueueCurationRouting:
    """Verify QUEUE_CURATE intent is reachable via the Router and Classifier."""

    def test_router_dispatches_queue_curate(self):
        from spotify_ai.ai.handlers.queue_curation_handler import (
            QueueCurationHandler,
        )
        from spotify_ai.ai.router import _INTENT_TO_HANDLER

        assert Intent.QUEUE_CURATE in _INTENT_TO_HANDLER
        assert _INTENT_TO_HANDLER[Intent.QUEUE_CURATE] is QueueCurationHandler

    def test_intent_classifier_matches_queue_keywords(self):
        from spotify_ai.ai.intent_classifier import IntentClassifier

        classifier = IntentClassifier()

        async def run():
            result = await classifier.classify("curate a queue for my road trip")
            assert result.intent == Intent.QUEUE_CURATE

        import asyncio

        asyncio.run(run())

    def test_intent_classifier_matches_next_track_keyword(self):
        from spotify_ai.ai.intent_classifier import IntentClassifier

        classifier = IntentClassifier()

        async def run():
            result = await classifier.classify("what to listen to next")
            assert result.intent == Intent.QUEUE_CURATE

        import asyncio

        asyncio.run(run())

    def test_recommend_still_matches_recommend_keyword(self):
        from spotify_ai.ai.intent_classifier import IntentClassifier

        classifier = IntentClassifier()

        async def run():
            result = await classifier.classify("recommend songs like Bohemian Rhapsody")
            assert result.intent == Intent.RECOMMEND

        import asyncio

        asyncio.run(run())
