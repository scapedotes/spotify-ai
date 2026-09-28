"""Tests for MemoryInjector — pre-turn memory recall into conversation context.

F-5 made the question path hybrid by default, so a store double used with a real
question now has to answer ``recall_hybrid`` (it is what the injector calls); a
double without it falls back to the vector path, which
``TestRetrievalStrategy`` pins explicitly.
"""

from unittest.mock import AsyncMock, MagicMock

from spotify_ai.ai.memory.injector import VECTOR_FLOOR, MemoryInjector


def _memories(*texts: str) -> list[dict]:
    """Recall-shaped memory dicts for a store double to return."""
    return [
        {
            "id": index,
            "memory_type": "preference",
            "memory_text": text,
            "similarity": 0.9,
        }
        for index, text in enumerate(texts, start=1)
    ]


class TestMemoryInjector:
    """Verify MemoryInjector recalls memories and blends them into context."""

    def test_inject_returns_context_with_memories(self):
        mock_store = MagicMock()
        mock_store.recall_hybrid = AsyncMock(
            return_value=[
                {
                    "id": 1,
                    "memory_type": "preference",
                    "memory_text": "User likes jazz",
                    "similarity": 0.9,
                },
            ]
        )
        injector = MemoryInjector(memory_store=mock_store)

        async def run():
            context = [{"role": "user", "content": "What do I like?"}]
            result = await injector.inject("s1", "What do I like?", context)
            assert len(result) == 2  # memory block + original
            assert result[0]["role"] == "system"
            assert "User likes jazz" in result[0]["content"]

        import asyncio

        asyncio.run(run())

    def test_inject_empty_when_no_memories(self):
        mock_store = MagicMock()
        mock_store.recall_hybrid = AsyncMock(return_value=[])
        mock_store.recall_memories = AsyncMock(return_value=[])
        injector = MemoryInjector(memory_store=mock_store)

        async def run():
            context = [{"role": "user", "content": "Hello"}]
            result = await injector.inject("s1", "Hello", context)
            assert result == context  # unchanged

        import asyncio

        asyncio.run(run())

    def test_inject_prepends_before_user_context(self):
        mock_store = MagicMock()
        mock_store.recall_hybrid = AsyncMock(
            return_value=[
                {
                    "id": 1,
                    "memory_type": "observation",
                    "memory_text": "User listens at night",
                    "similarity": 0.8,
                },
            ]
        )
        injector = MemoryInjector(memory_store=mock_store)

        async def run():
            context = [{"role": "user", "content": "Test"}]
            result = await injector.inject("s1", "Test", context)
            # A role the LLM APIs accept: a bespoke one ("memory_context")
            # made Gemini reject every request with a valid-role 400.
            assert result[0]["role"] == "system"
            assert result[1] == context[0]

        import asyncio

        asyncio.run(run())

    def test_inject_uses_recall_all_when_no_query(self):
        mock_store = MagicMock()
        mock_store.recall_hybrid = AsyncMock(return_value=[])  # no match
        mock_store.recall_all = AsyncMock(
            return_value=[
                {
                    "id": 1,
                    "memory_type": "preference",
                    "memory_text": "Cold start memory",
                    "similarity": None,
                },
            ]
        )
        injector = MemoryInjector(memory_store=mock_store)

        async def run():
            context = [{"role": "user", "content": "Hi"}]
            result = await injector.inject("s1", "Hi", context, always_inject=True)
            assert len(result) == 2
            mock_store.recall_all.assert_called_once()

        import asyncio

        asyncio.run(run())

    def test_inject_formats_memories_correctly(self):
        mock_store = MagicMock()
        mock_store.recall_hybrid = AsyncMock(
            return_value=[
                {
                    "id": 1,
                    "memory_type": "preference",
                    "memory_text": "Pref A",
                    "similarity": 0.9,
                },
                {
                    "id": 2,
                    "memory_type": "observation",
                    "memory_text": "Obs B",
                    "similarity": 0.85,
                },
            ]
        )
        injector = MemoryInjector(memory_store=mock_store)

        async def run():
            context = [{"role": "user", "content": "Q"}]
            result = await injector.inject("s1", "Q", context)
            content = result[0]["content"]
            assert "Pref A" in content
            assert "Obs B" in content
            assert "preference" in content
            assert "observation" in content

        import asyncio

        asyncio.run(run())

    def test_inject_with_mood_filter_calls_recall_by_mood(self):
        mock_store = MagicMock()
        mock_store.recall_by_mood = AsyncMock(
            return_value=[
                {
                    "id": 1,
                    "memory_type": "sentimental",
                    "memory_text": "User loves jazz",
                    "mood_tag": "happy",
                },
            ]
        )
        injector = MemoryInjector(memory_store=mock_store)

        async def run():
            context = [{"role": "user", "content": "What do I like?"}]
            result = await injector.inject(
                "s1", "What do I like?", context, mood_filter=["happy", "excited"]
            )
            assert len(result) == 2
            assert "User loves jazz" in result[0]["content"]
            mock_store.recall_by_mood.assert_called_once_with(
                session_id="s1", mood_tags=["happy", "excited"], top_k=5
            )
            mock_store.recall_memories.assert_not_called()

        import asyncio

        asyncio.run(run())

    def test_inject_with_sentimental_only_calls_recall_sentimental(self):
        mock_store = MagicMock()
        mock_store.recall_sentimental = AsyncMock(
            return_value=[
                {
                    "id": 1,
                    "memory_type": "sentimental",
                    "memory_text": "User strongly dislikes country",
                    "sentiment_score": 0.1,
                    "mood_tag": "sad",
                },
            ]
        )
        injector = MemoryInjector(memory_store=mock_store)

        async def run():
            context = [{"role": "user", "content": "What do I hate?"}]
            result = await injector.inject(
                "s1", "What do I hate?", context, sentimental_only=True
            )
            assert len(result) == 2
            mock_store.recall_sentimental.assert_called_once_with(
                session_id="s1", top_k=5, polarity_threshold=0.3
            )

        import asyncio

        asyncio.run(run())

    def test_inject_with_polarity_threshold_passes_it_through(self):
        mock_store = MagicMock()
        mock_store.recall_sentimental = AsyncMock(return_value=[])
        injector = MemoryInjector(memory_store=mock_store)

        async def run():
            context = [{"role": "user", "content": "test"}]
            result = await injector.inject(
                "s1", "test", context, sentimental_only=True, polarity_threshold=0.4
            )
            assert result == context  # no memories, unchanged
            mock_store.recall_sentimental.assert_called_once_with(
                session_id="s1", top_k=5, polarity_threshold=0.4
            )

        import asyncio

        asyncio.run(run())

    def test_inject_mood_filter_takes_priority_over_vector(self):
        """When mood_filter is set, should NOT fall through to vector recall."""
        mock_store = MagicMock()
        mock_store.recall_by_mood = AsyncMock(return_value=[])
        injector = MemoryInjector(memory_store=mock_store)

        async def run():
            context = [{"role": "user", "content": "test"}]
            result = await injector.inject("s1", "test", context, mood_filter=["happy"])
            assert result == context  # no memories
            mock_store.recall_by_mood.assert_called_once()
            mock_store.recall_memories.assert_not_called()
            mock_store.recall_all.assert_not_called()

        import asyncio

        asyncio.run(run())

    def test_inject_recall_failure_returns_original_context(self):
        """When recall raises an exception, return the original context unchanged."""
        mock_store = MagicMock()
        mock_store.recall_hybrid = AsyncMock(side_effect=Exception("DB down"))
        injector = MemoryInjector(memory_store=mock_store)

        async def run():
            context = [{"role": "user", "content": "hello"}]
            result = await injector.inject("s1", "hello", context)
            assert result == context

        import asyncio

        asyncio.run(run())


class _VectorOnlyStore:
    """A store double from before F-5: cosine recall, no hybrid.

    Not a MagicMock on purpose — a MagicMock answers *any* attribute, so it
    cannot show what happens when a store really lacks ``recall_hybrid``.
    """

    def __init__(self, memories: list[dict]) -> None:
        self.memories = memories
        self.calls: list[dict] = []

    async def recall_memories(self, **kwargs) -> list[dict]:
        """Record the call and answer it."""
        self.calls.append(kwargs)
        return list(self.memories)

    async def recall_all(self, **_kwargs) -> list[dict]:
        """The freshness fallback."""
        return []


class TestRetrievalStrategy:
    """Which recall path the injector takes, and what it does when one is gone."""

    def test_hybrid_is_the_default(self):
        mock_store = MagicMock()
        mock_store.recall_hybrid = AsyncMock(return_value=_memories("User likes jazz"))
        injector = MemoryInjector(memory_store=mock_store)

        async def run():
            result = await injector.inject(
                "s1", "What do I like?", [{"role": "user", "content": "x"}]
            )
            assert len(result) == 2
            mock_store.recall_hybrid.assert_called_once_with(
                session_id="s1", query_text="What do I like?", top_k=5
            )
            mock_store.recall_memories.assert_not_called()

        import asyncio

        asyncio.run(run())

    def test_vector_mode_keeps_the_cosine_floor(self):
        # The escape hatch F-6's fallback is built against: it must behave
        # exactly as recall did before this item, floor included.
        mock_store = MagicMock()
        mock_store.recall_memories = AsyncMock(
            return_value=_memories("User likes jazz")
        )
        injector = MemoryInjector(memory_store=mock_store, retrieval="vector")

        async def run():
            result = await injector.inject(
                "s1", "What do I like?", [{"role": "user", "content": "x"}]
            )
            assert len(result) == 2
            mock_store.recall_memories.assert_called_once_with(
                session_id="s1",
                query_text="What do I like?",
                top_k=5,
                threshold=VECTOR_FLOOR,
            )
            mock_store.recall_hybrid.assert_not_called()

        import asyncio

        asyncio.run(run())

    def test_a_store_without_hybrid_falls_back_to_cosine(self):
        store = _VectorOnlyStore(_memories("User likes jazz"))
        injector = MemoryInjector(memory_store=store)

        async def run():
            result = await injector.inject(
                "s1", "What do I like?", [{"role": "user", "content": "x"}]
            )
            # The turn keeps its memories instead of losing them to an
            # AttributeError, and the fallback is a real call, not a silent skip.
            assert len(result) == 2
            assert "User likes jazz" in result[0]["content"]
            assert store.calls == [
                {
                    "session_id": "s1",
                    "query_text": "What do I like?",
                    "top_k": 5,
                    "threshold": VECTOR_FLOOR,
                }
            ]

        import asyncio

        asyncio.run(run())

    def test_an_unknown_mode_is_rejected_loudly(self):
        import pytest

        with pytest.raises(ValueError, match="retrieval must be one of"):
            MemoryInjector(memory_store=MagicMock(), retrieval="semantic")

    def test_a_failing_recall_never_escapes_into_the_turn(self):
        async def boom(**_kwargs):
            raise RuntimeError("the vector lane is down")

        class _Boom:
            recall_hybrid = staticmethod(boom)

        injector = MemoryInjector(memory_store=_Boom())

        async def run():
            context = [{"role": "user", "content": "hello"}]
            result = await injector.inject("s1", "hello there", context)
            assert result == context

        import asyncio

        asyncio.run(run())
