"""Tests for MemoryExtractor — LLM-based memory extraction from turns."""

import json
from unittest.mock import AsyncMock, MagicMock

from spotify_ai.ai.memory.extractor import MemoryExtractor


class TestMemoryExtractor:
    """Verify MemoryExtractor analyzes turns and stores memories."""

    def test_extract_returns_memories(self):
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(
            return_value=json.dumps(
                [
                    {"type": "preference", "content": "User enjoys rock music"},
                    {"type": "observation", "content": "User listens at night"},
                ]
            )
        )
        mock_store = MagicMock()
        mock_store.store_memory = AsyncMock(side_effect=[1, 2])
        extractor = MemoryExtractor(llm=mock_llm, memory_store=mock_store)

        async def run():
            result = await extractor.extract("s1", "What do I like?", "You like rock!")
            assert isinstance(result, list)
            assert len(result) == 2
            assert result[0]["type"] == "preference"
            mock_store.store_memory.assert_awaited()

        import asyncio

        asyncio.run(run())

    def test_extract_empty_when_no_llm_output(self):
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value="null")
        mock_store = MagicMock()
        extractor = MemoryExtractor(llm=mock_llm, memory_store=mock_store)

        async def run():
            result = await extractor.extract("s1", "Hi", "Hello")
            assert result == []

        import asyncio

        asyncio.run(run())

    def test_extract_filtered_by_valid_types(self):
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(
            return_value=json.dumps(
                [
                    {"type": "preference", "content": "User likes long ambient sets"},
                    {"type": "invalid_type", "content": "Should be skipped"},
                    {"type": "observation", "content": "User listens late at night"},
                ]
            )
        )
        mock_store = MagicMock()
        mock_store.store_memory = AsyncMock(side_effect=[1, 3])
        extractor = MemoryExtractor(llm=mock_llm, memory_store=mock_store)

        async def run():
            result = await extractor.extract("s1", "test", "answer")
            assert len(result) == 2
            assert all(
                m["type"]
                in ("preference", "observation", "behavioral_pattern", "sentimental")
                for m in result
            )

        import asyncio

        asyncio.run(run())

    def test_extract_accepts_sentimental_type(self):
        """sentimental is now a valid memory type and should be stored."""
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(
            return_value=json.dumps(
                [
                    {
                        "type": "sentimental",
                        "content": "User loves nostalgic 90s hip-hop",
                    },
                ]
            )
        )
        mock_store = MagicMock()
        mock_store.store_memory = AsyncMock(return_value=1)
        extractor = MemoryExtractor(llm=mock_llm, memory_store=mock_store)

        async def run():
            result = await extractor.extract("s1", "test", "answer")
            assert len(result) == 1
            assert result[0]["type"] == "sentimental"
            mock_store.store_memory.assert_awaited_once()

        import asyncio

        asyncio.run(run())

    def test_extract_stores_sentimental_with_sentiment_score(self):
        """Extracted sentimental memories should include sentiment scoring."""
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(
            return_value=json.dumps(
                [
                    {"type": "sentimental", "content": "User hates loud music"},
                ]
            )
        )
        mock_store = MagicMock()
        mock_store.store_memory = AsyncMock(return_value=1)
        extractor = MemoryExtractor(llm=mock_llm, memory_store=mock_store)

        async def run():
            result = await extractor.extract("s1", "test", "answer")
            assert len(result) == 1
            # Check store_memory was called with sentiment-related kwargs
            call_kwargs = mock_store.store_memory.call_args.kwargs
            assert call_kwargs["session_id"] == "s1"
            assert call_kwargs["memory_text"] == "User hates loud music"
            assert "sentiment_score" in call_kwargs
            assert "mood_tag" in call_kwargs

        import asyncio

        asyncio.run(run())

    def test_extract_handles_malformed_json(self):
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value="not valid json")
        mock_store = MagicMock()
        extractor = MemoryExtractor(llm=mock_llm, memory_store=mock_store)

        async def run():
            result = await extractor.extract("s1", "test", "answer")
            assert result == []

        import asyncio

        asyncio.run(run())
