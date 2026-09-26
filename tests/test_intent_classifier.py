"""Tests for the IntentClassifier."""

from spotify_ai.ai.handlers import Intent
from spotify_ai.ai.intent_classifier import IntentClassifier


class TestIntentClassifier:
    """Verify intent classification for each intent type."""

    def test_unknown_default(self):
        classifier = IntentClassifier()  # no LLM — uses fallback
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify("Hello, how are you?")

        import asyncio

        asyncio.run(run())
        assert result is not None
        assert result.intent == Intent.UNKNOWN

    def test_query_db_keyword_stats(self):
        classifier = IntentClassifier()
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify("What are my top artists of 2025?")

        import asyncio

        asyncio.run(run())
        assert result.intent == Intent.QUERY_DB

    def test_recommend_keyword(self):
        classifier = IntentClassifier()
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify("Recommend songs like Bohemian Rhapsody")

        import asyncio

        asyncio.run(run())
        assert result.intent == Intent.RECOMMEND

    def test_search_artist_keyword(self):
        classifier = IntentClassifier()
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify("Find tracks by Radiohead")

        import asyncio

        asyncio.run(run())
        assert result.intent == Intent.SEARCH_ARTIST

    def test_search_web_keyword(self):
        classifier = IntentClassifier()
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify("Search web for latest album releases")

        import asyncio

        asyncio.run(run())
        assert result.intent == Intent.SEARCH_WEB

    def test_search_lyrics_keyword(self):
        classifier = IntentClassifier()
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify(
                "What are the lyrics to Hotel California?"
            )

        import asyncio

        asyncio.run(run())
        assert result.intent == Intent.SEARCH_LYRICS

    def test_nostalgia_keyword(self):
        classifier = IntentClassifier()
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify("What was I listening to 3 years ago?")

        import asyncio

        asyncio.run(run())
        assert result.intent == Intent.NOSTALGIA

    def test_gap_analysis_keyword(self):
        classifier = IntentClassifier()
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify(
                "Which albums have I not finished listening to?"
            )

        import asyncio

        asyncio.run(run())
        assert result.intent == Intent.GAP_ANALYSIS

    def test_store_memory_keyword(self):
        classifier = IntentClassifier()
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify(
                "Remember that I love lo-fi music on rainy days"
            )

        import asyncio

        asyncio.run(run())
        assert result.intent == Intent.STORE_MEMORY

    def test_recall_memory_keyword(self):
        classifier = IntentClassifier()
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify("What do you remember about me?")

        import asyncio

        asyncio.run(run())
        assert result.intent == Intent.RECALL_MEMORY

    def test_confidence_on_keyword_match(self):
        classifier = IntentClassifier()
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify("What are my stats for this week?")

        import asyncio

        asyncio.run(run())
        assert result.confidence >= 0.5

    def test_extracts_params(self):
        classifier = IntentClassifier()
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify(
                "How many hours did I listen to in 2025?"
            )

        import asyncio

        asyncio.run(run())
        assert "question" in result.params or "query" in result.params

    def test_queue_curate_keyword(self):
        classifier = IntentClassifier()
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify("curate a queue for tonight")

        import asyncio

        asyncio.run(run())
        assert result.intent == Intent.QUEUE_CURATE

    def test_queue_curate_next_track(self):
        classifier = IntentClassifier()
        result = None

        async def run():
            nonlocal result
            result = await classifier.classify("what to listen to next")

        import asyncio

        asyncio.run(run())
        assert result.intent == Intent.QUEUE_CURATE
