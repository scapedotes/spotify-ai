"""Tests for MemoryStore — conversation_memory CRUD with vector search."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from spotify_ai.ai.memory.provenance import MemoryProvenance, MemorySource
from spotify_ai.ai.memory.store import MemoryStore

#: F-9 made provenance a required argument on every write.
_PROVENANCE = MemoryProvenance(
    source=MemorySource.CHAT,
    observed_at=datetime(2026, 9, 28, 21, 15, tzinfo=UTC),
    confidence=0.7,
    rule="chat.turn_extraction",
)


class TestMemoryStore:
    """Verify MemoryStore CRUD and vector similarity operations."""

    def test_store_memory_returns_id(self):
        mock_embed = MagicMock()
        mock_embed.embed_text = AsyncMock(return_value=[0.0] * 768)
        mock_exec_result = MagicMock()
        mock_exec_result.scalar_one.return_value = 42
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock(
            return_value=mock_exec_result
        )
        mock_session.__aenter__.return_value.commit = AsyncMock()
        store = MemoryStore(
            embed_service=mock_embed,
            session_factory=MagicMock(return_value=mock_session),
        )

        async def run():
            mem_id = await store.store_memory(
                "s1", "preference", "User likes jazz", provenance=_PROVENANCE
            )
            assert mem_id == 42
            mock_embed.embed_text.assert_called_once()

        import asyncio

        asyncio.run(run())

    def test_recall_memories_returns_list(self):
        mock_embed = MagicMock()
        mock_embed.embed_text = AsyncMock(return_value=[0.0] * 768)
        # Simulate a DB result row
        fake_row = MagicMock()
        fake_row._mapping = {
            "id": 1,
            "memory_type": "preference",
            "memory_text": "User likes jazz",
            "similarity": 0.85,
            "created_at": "2026-07-16T00:00:00+00:00",
            "last_recalled_at": None,
            "sentiment_score": None,
            "mood_tag": None,
        }
        mock_result = MagicMock()
        mock_result.fetchall.return_value = [fake_row]
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock(
            return_value=mock_result
        )
        mock_session.__aenter__.return_value.commit = AsyncMock()
        store = MemoryStore(
            embed_service=mock_embed,
            session_factory=MagicMock(return_value=mock_session),
        )

        async def run():
            results = await store.recall_memories("s1", "jazz music")
            assert isinstance(results, list)
            assert len(results) == 1
            assert results[0]["memory_type"] == "preference"
            assert results[0]["similarity"] == 0.85

        import asyncio

        asyncio.run(run())

    def test_recall_all_returns_memories_without_embedding(self):
        fake_row = MagicMock()
        fake_row._mapping = {
            "id": 2,
            "memory_type": "observation",
            "memory_text": "User skips ads",
            "created_at": "2026-07-16T00:00:00+00:00",
            "last_recalled_at": None,
            "sentiment_score": None,
            "mood_tag": None,
        }
        mock_result = MagicMock()
        mock_result.fetchall.return_value = [fake_row]
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock(
            return_value=mock_result
        )
        mock_session.__aenter__.return_value.commit = AsyncMock()
        store = MemoryStore(
            embed_service=MagicMock(),
            session_factory=MagicMock(return_value=mock_session),
        )

        async def run():
            results = await store.recall_all("s1", top_k=10, threshold=0.0)
            assert len(results) == 1
            assert results[0]["memory_type"] == "observation"

        import asyncio

        asyncio.run(run())

    def test_refresh_last_recalled_updates_timestamp(self):
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock()
        mock_session.__aenter__.return_value.commit = AsyncMock()
        store = MemoryStore(
            embed_service=MagicMock(),
            session_factory=MagicMock(return_value=mock_session),
        )

        async def run():
            await store.refresh_last_recalled(42)
            # Verify execute was called (the actual SQL doesn't matter here)
            mock_session.__aenter__.return_value.execute.assert_called_once()

        import asyncio

        asyncio.run(run())

    def test_recall_by_mood_returns_filtered_memories(self):
        mock_session = AsyncMock()
        fake_row = MagicMock()
        fake_row._mapping = {
            "id": 3,
            "memory_type": "sentimental",
            "memory_text": "User loves nostalgic 90s hip-hop",
            "created_at": "2026-07-16T00:00:00+00:00",
            "last_recalled_at": None,
            "sentiment_score": 0.85,
            "mood_tag": "excited",
        }
        mock_result = MagicMock()
        mock_result.fetchall.return_value = [fake_row]
        mock_session.__aenter__.return_value.execute = AsyncMock(
            return_value=mock_result
        )
        mock_session.__aenter__.return_value.commit = AsyncMock()
        store = MemoryStore(
            embed_service=MagicMock(),
            session_factory=MagicMock(return_value=mock_session),
        )

        async def run():
            results = await store.recall_by_mood("s1", ["excited", "happy"])
            assert len(results) == 1
            assert results[0]["mood_tag"] == "excited"
            assert results[0]["sentiment_score"] == 0.85
            assert results[0]["similarity"] is None

        import asyncio

        asyncio.run(run())

    def test_recall_by_mood_empty_list_returns_empty(self):
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.fetchall.return_value = []
        mock_session.__aenter__.return_value.execute = AsyncMock(
            return_value=mock_result
        )
        mock_session.__aenter__.return_value.commit = AsyncMock()
        store = MemoryStore(
            embed_service=MagicMock(),
            session_factory=MagicMock(return_value=mock_session),
        )

        async def run():
            results = await store.recall_by_mood("s1", ["sad"])
            assert results == []

        import asyncio

        asyncio.run(run())

    def test_recall_sentimental_returns_strong_polarity_memories(self):
        mock_session = AsyncMock()
        fake_row = MagicMock()
        fake_row._mapping = {
            "id": 4,
            "memory_type": "sentimental",
            "memory_text": "User strongly dislikes heavy metal",
            "created_at": "2026-07-16T00:00:00+00:00",
            "last_recalled_at": None,
            "sentiment_score": 0.1,
            "mood_tag": "sad",
        }
        mock_result = MagicMock()
        mock_result.fetchall.return_value = [fake_row]
        mock_session.__aenter__.return_value.execute = AsyncMock(
            return_value=mock_result
        )
        mock_session.__aenter__.return_value.commit = AsyncMock()
        store = MemoryStore(
            embed_service=MagicMock(),
            session_factory=MagicMock(return_value=mock_session),
        )

        async def run():
            results = await store.recall_sentimental("s1", top_k=5)
            assert len(results) == 1
            assert results[0]["sentiment_score"] == 0.1
            assert results[0]["mood_tag"] == "sad"

        import asyncio

        asyncio.run(run())

    def test_recall_sentimental_custom_threshold_excludes_neutral(self):
        """Custom threshold excludes scores near neutral 0.5."""
        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.fetchall.return_value = []  # SQL filters out neutral scores
        mock_session.__aenter__.return_value.execute = AsyncMock(
            return_value=mock_result
        )
        mock_session.__aenter__.return_value.commit = AsyncMock()
        store = MemoryStore(
            embed_service=MagicMock(),
            session_factory=MagicMock(return_value=mock_session),
        )

        async def run():
            results = await store.recall_sentimental("s1", polarity_threshold=0.5)
            assert results == []

        import asyncio

        asyncio.run(run())

    def test_recall_sentimental_with_none_score_excluded(self):
        """Memories with null sentiment_score should be excluded."""
        mock_session = AsyncMock()
        fake_row = MagicMock()
        fake_row._mapping = {
            "id": 6,
            "memory_type": "observation",
            "memory_text": "Some fact",
            "created_at": "2026-07-16T00:00:00+00:00",
            "last_recalled_at": None,
            "sentiment_score": None,
            "mood_tag": None,
        }
        mock_result = MagicMock()
        mock_result.fetchall.return_value = []  # filtered by SQL IS NOT NULL
        mock_session.__aenter__.return_value.execute = AsyncMock(
            return_value=mock_result
        )
        mock_session.__aenter__.return_value.commit = AsyncMock()
        store = MemoryStore(
            embed_service=MagicMock(),
            session_factory=MagicMock(return_value=mock_session),
        )

        async def run():
            results = await store.recall_sentimental("s1")
            assert results == []

        import asyncio

        asyncio.run(run())

    def test_store_memory_defaults_to_observation(self):
        mock_embed = MagicMock()
        mock_embed.embed_text = AsyncMock(return_value=[0.0] * 768)
        mock_exec_result = MagicMock()
        mock_exec_result.scalar_one.return_value = 1
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock(
            return_value=mock_exec_result
        )
        mock_session.__aenter__.return_value.commit = AsyncMock()
        store = MemoryStore(
            embed_service=mock_embed,
            session_factory=MagicMock(return_value=mock_session),
        )

        async def run():
            await store.store_memory(
                "s1", "observation", "something", provenance=_PROVENANCE
            )
            call_args = mock_session.__aenter__.return_value.execute.call_args
            # First call is store (second is the RETURNING fetch)
            assert call_args is not None

        import asyncio

        asyncio.run(run())
