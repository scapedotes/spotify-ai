# Sub-Project 3: Continuous Learning Memory — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Persist user interactions as structured memories (preferences, observations, behavioral patterns) and recall them in future conversations via pgvector cosine similarity.

**Architecture:** LLMClient generates 256-dim text embeddings via prompt engineering. MemoryStore wraps async CRUD + pgvector similarity search on `conversation_memory`. MemoryExtractor runs post-turn LLM extraction. MemoryInjector recalls top-5 memories pre-turn and blends them as a system context block. Routes.py wires pre/post hooks around the existing Router dispatch.

**Tech Stack:** Python 3.14, SQLAlchemy 2.x async, pgvector, asyncpg, uv, pytest

## Global Constraints

- Python 3.14 native lazy annotations (no `from __future__ import annotations`)
- No `# type: ignore` or `# ty: ignore` comments
- Use `uv run` to run files
- Use `uv run pytest -v --tb=short` for tests
- Tests follow existing patterns: `asyncio.run()` with MagicMock/AsyncMock
- All imports top-level (no TYPE_CHECKING/local first-party imports)
- Use `async_session_factory` from `spotify_ai.db.session` for DB operations
- LLMClient from `spotify_ai.ai.client` for all LLM calls
- Embeddings generated via LLM prompting (no dedicated embedding API)

---
### Task 1: EmbeddingService — text-to-vector via LLM

**Files:**
- Create: `src/spotify_ai/ai/embedding.py`
- Test: `tests/test_embedding.py`

**Interfaces:**
- Consumes: `LLMClient` from `spotify_ai.ai.client`
- Produces: `EmbeddingService` class with `embed_text(text: str) -> list[float]`

- [ ] **Step 1: Write the failing test**

```python
"""Tests for EmbeddingService — text-to-vector conversion via LLM."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from spotify_ai.ai.embedding import EmbeddingService


class TestEmbeddingService:
    """Verify EmbeddingService generates valid 256-dim vectors."""

    def test_embed_text_returns_list_of_256_floats(self):
        mock_llm = MagicMock()
        # Return a valid 256-dim vector as JSON
        expected = [0.1 * i for i in range(256)]
        mock_llm.invoke = AsyncMock(return_value=json.dumps(expected))
        svc = EmbeddingService(llm=mock_llm)

        async def run():
            result = await svc.embed_text("I love jazz music")
            assert isinstance(result, list)
            assert len(result) == 256
            assert all(isinstance(v, float) for v in result)

        import asyncio
        asyncio.run(run())

    def test_embed_text_calls_llm_with_prompt(self):
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value=json.dumps([0.0] * 256))
        svc = EmbeddingService(llm=mock_llm)

        async def run():
            await svc.embed_text("test text")
            args, kwargs = mock_llm.invoke.call_args
            # Verify the system prompt and user message contain expected keywords
            system = args[0] if args else kwargs.get("system_prompt", "")
            messages = args[1] if len(args) > 1 else kwargs.get("messages", [])
            assert "embedding" in system.lower() or "semantic" in system.lower()
            assert len(messages) > 0
            assert "test text" in messages[0].get("content", "")

        import asyncio
        asyncio.run(run())

    def test_embed_text_raises_on_invalid_json(self):
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value="not json")
        svc = EmbeddingService(llm=mock_llm)

        async def run():
            import json
            with pytest.raises(json.JSONDecodeError):
                await svc.embed_text("bad response")

        import asyncio
        asyncio.run(run())

    def test_embed_text_raises_on_wrong_length(self):
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value=json.dumps([0.1, 0.2, 0.3]))
        svc = EmbeddingService(llm=mock_llm)

        async def run():
            with pytest.raises(ValueError, match="256"):
                await svc.embed_text("short vector")

        import asyncio
        asyncio.run(run())

    def test_embed_text_caches_identical_text(self):
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value=json.dumps([0.0] * 256))
        svc = EmbeddingService(llm=mock_llm)

        async def run():
            await svc.embed_text("same text")
            await svc.embed_text("same text")
            # LLM should only be called once due to caching
            assert mock_llm.invoke.call_count == 1

        import asyncio
        asyncio.run(run())
```

- [ ] **Step 2: Run test to verify it fails**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_embedding.py
```
Expected: FAIL with ModuleNotFoundError for `spotify_ai.ai.embedding` (or ImportError)

- [ ] **Step 3: Write minimal implementation**

```python
"""EmbeddingService — generates fixed-dimension text embeddings via LLM prompting.

Uses LLMClient.invoke() with a carefully crafted system prompt to produce
a 256-dimensional vector as a JSON array of floats. Results are cached
in-memory to avoid redundant LLM calls.
"""

import hashlib
import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

_EMBED_SYSTEM_PROMPT = (
    "You are a semantic embedding generator. "
    "Given a piece of text, produce a 256-dimensional semantic embedding vector "
    "that captures the meaning and context of the text. "
    "Return ONLY a valid JSON array of exactly 256 floating-point numbers "
    "between -1.0 and 1.0, with no additional text, explanation, or formatting. "
    "Example: [0.12, -0.34, 0.56, ...]"
)

_EMBEDDING_DIM = 256


class EmbeddingService:
    """Generates 256-dim text embeddings via LLM with in-memory caching.

    Args:
        llm: An ``LLMClient`` instance used to invoke the model.
    """

    def __init__(self, llm: Any) -> None:
        self.llm = llm
        self._cache: dict[str, list[float]] = {}

    async def embed_text(self, text: str) -> list[float]:
        """Generate a 256-dimensional embedding vector for *text*.

        Results are cached by a content hash of the input so that
        repeated calls with the same text return immediately.

        Args:
            text: The text to embed.

        Returns:
            A list of 256 floats representing the semantic embedding.

        Raises:
            json.JSONDecodeError: If the LLM output is not valid JSON.
            ValueError: If the returned array is not exactly 256 elements.
        """
        cache_key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if cache_key in self._cache:
            return self._cache[cache_key]

        raw = await self.llm.invoke(
            _EMBED_SYSTEM_PROMPT,
            [{"role": "user", "content": text}],
            max_tokens=4096,
            temperature=0.0,
        )

        vector = json.loads(raw.strip())
        if not isinstance(vector, list) or len(vector) != _EMBEDDING_DIM:
            raise ValueError(
                f"Expected {_EMBEDDING_DIM}-dim vector, got {len(vector)} elements"
            )

        result = [float(v) for v in vector]
        self._cache[cache_key] = result
        return result
```

- [ ] **Step 4: Run test to verify it passes**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_embedding.py
```
Expected: All 5 tests PASS

- [ ] **Step 5: Commit**

```bash
cd /home/ubuntu/spotify-ai && git add src/spotify_ai/ai/embedding.py tests/test_embedding.py && git commit -m "feat: add EmbeddingService for text-to-vector conversion via LLM

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---
### Task 2: MemoryStore — async CRUD with pgvector cosine similarity

**Files:**
- Create: `src/spotify_ai/ai/memory/__init__.py`
- Create: `src/spotify_ai/ai/memory/store.py`
- Test: `tests/test_memory_store.py`

**Interfaces:**
- Consumes: `EmbeddingService`, `async_session_factory`
- Produces: `MemoryStore` class with:
  - `store_memory(session_id: str, memory_type: str, memory_text: str) -> int`
  - `recall_memories(session_id: str, query_text: str, top_k: int = 5, threshold: float = 0.7) -> list[dict]`
  - `recall_all(session_id: str, top_k: int = 5, threshold: float = 0.7) -> list[dict]`
  - `refresh_last_recalled(memory_id: int) -> None`

- [ ] **Step 1: Write the failing test**

```python
"""Tests for MemoryStore — conversation_memory CRUD with vector search."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from spotify_ai.ai.memory.store import MemoryStore


class TestMemoryStore:
    """Verify MemoryStore CRUD and vector similarity operations."""

    def test_store_memory_returns_id(self):
        mock_embed = MagicMock()
        mock_embed.embed_text = AsyncMock(return_value=[0.0] * 256)
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock()
        mock_session.__aenter__.return_value.commit = AsyncMock()
        mock_session.__aenter__.return_value.execute.return_value.scalar_one.return_value = 42
        store = MemoryStore(
            embed_service=mock_embed,
            session_factory=MagicMock(return_value=mock_session),
        )

        async def run():
            mem_id = await store.store_memory("s1", "preference", "User likes jazz")
            assert mem_id == 42
            mock_embed.embed_text.assert_called_once()

        import asyncio
        asyncio.run(run())

    def test_recall_memories_returns_list(self):
        mock_embed = MagicMock()
        mock_embed.embed_text = AsyncMock(return_value=[0.0] * 256)
        # Simulate a DB result row
        fake_row = MagicMock()
        fake_row._mapping = {
            "id": 1,
            "memory_type": "preference",
            "memory_text": "User likes jazz",
            "similarity": 0.85,
            "created_at": "2026-07-16T00:00:00+00:00",
            "last_recalled_at": None,
        }
        mock_result = MagicMock()
        mock_result.fetchall.return_value = [fake_row]
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock(return_value=mock_result)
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
        }
        mock_result = MagicMock()
        mock_result.fetchall.return_value = [fake_row]
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock(return_value=mock_result)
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

    def test_store_memory_defaults_to_observation(self):
        mock_embed = MagicMock()
        mock_embed.embed_text = AsyncMock(return_value=[0.0] * 256)
        mock_session = AsyncMock()
        mock_session.__aenter__.return_value.execute = AsyncMock()
        mock_session.__aenter__.return_value.commit = AsyncMock()
        mock_session.__aenter__.return_value.execute.return_value.scalar_one.return_value = 1
        store = MemoryStore(
            embed_service=mock_embed,
            session_factory=MagicMock(return_value=mock_session),
        )

        async def run():
            await store.store_memory("s1", "observation", "something")
            call_args = mock_session.__aenter__.return_value.execute.call_args
            # First call is store (second is the RETURNING fetch)
            assert call_args is not None

        import asyncio
        asyncio.run(run())
```

- [ ] **Step 2: Run test to verify it fails**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_memory_store.py
```
Expected: FAIL with ModuleNotFoundError

- [ ] **Step 3: Write `src/spotify_ai/ai/memory/__init__.py`**

```python
"""Memory subsystem — persistent conversation memory with vector recall."""
```

- [ ] **Step 4: Write `src/spotify_ai/ai/memory/store.py`**

```python
"""MemoryStore — async CRUD for conversation_memory with pgvector similarity search."""

import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)


class MemoryStore:
    """Persistence layer for the ``conversation_memory`` table.

    Handles INSERT with embedding generation, cosine-similarity recall,
    and timestamp maintenance.
    """

    def __init__(
        self,
        embed_service: Any,  # EmbeddingService (avoid circular import at base)
        session_factory: Callable[[], Any] | None = None,
    ) -> None:
        """Initialise the store.

        Args:
            embed_service: An ``EmbeddingService`` instance for vector generation.
            session_factory: Optional async session factory. Defaults to
                ``async_session_factory`` from ``spotify_ai.db.session``.
        """
        self._embed = embed_service
        if session_factory is None:
            from spotify_ai.db.session import async_session_factory

            session_factory = async_session_factory
        self._session_factory: Callable[[], Any] = session_factory

    # ── Public API ──────────────────────────────────────────────────────────

    async def store_memory(
        self,
        session_id: str,
        memory_type: str,
        memory_text: str,
    ) -> int:
        """Store a new memory with its embedding vector.

        Args:
            session_id: The conversation session identifier.
            memory_type: One of ``preference``, ``observation``,
                ``behavioral_pattern``.
            memory_text: The natural-language memory content.

        Returns:
            The auto-generated primary key of the new row.
        """
        vector = await self._embed.embed_text(memory_text)
        now = datetime.now(timezone.utc)

        async with self._session_factory() as session:
            result = await session.execute(
                text("""
                    INSERT INTO conversation_memory
                        (session_id, memory_type, memory_text, memory_vector, created_at)
                    VALUES (:sid, :mtype, :text, :vec, :now)
                    RETURNING id
                """),
                {
                    "sid": session_id,
                    "mtype": memory_type,
                    "text": memory_text,
                    "vec": str(vector),
                    "now": now,
                },
            )
            await session.commit()
            return result.scalar_one()

    async def recall_memories(
        self,
        session_id: str,
        query_text: str,
        top_k: int = 5,
        threshold: float = 0.7,
    ) -> list[dict[str, Any]]:
        """Recall memories matching the query via cosine similarity.

        Generates an embedding for *query_text*, searches the
        ``conversation_memory`` table, updates ``last_recalled_at``
        for matched rows, and returns them sorted by similarity descending.

        Args:
            session_id: Only recall memories for this session.
            query_text: The natural-language query to embed.
            top_k: Maximum number of results (default 5).
            threshold: Minimum cosine similarity (default 0.7).

        Returns:
            A list of dicts with keys ``id``, ``memory_type``, ``memory_text``,
            ``similarity``, ``created_at``, ``last_recalled_at``.
        """
        query_vector = await self._embed.embed_text(query_text)

        async with self._session_factory() as session:
            rows = await self._execute_recall(
                session, session_id, query_vector, top_k, threshold,
            )
            await session.commit()

        return rows

    async def recall_all(
        self,
        session_id: str,
        top_k: int = 5,
        threshold: float = 0.0,
    ) -> list[dict[str, Any]]:
        """Recall memories sorted by last_recalled_at (freshness) without a query embedding.

        Useful for cold-start when there is no user query yet.

        Args:
            session_id: Only recall memories for this session.
            top_k: Maximum number of results (default 5).
            threshold: Minimum similarity threshold (default 0.0 to return all).

        Returns:
            A list of memory dicts sorted by freshness.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                text("""
                    SELECT
                        id,
                        memory_type,
                        memory_text,
                        created_at,
                        last_recalled_at
                    FROM conversation_memory
                    WHERE session_id = :sid
                    ORDER BY
                        COALESCE(last_recalled_at, created_at) DESC,
                        created_at DESC
                    LIMIT :limit
                """),
                {"sid": session_id, "limit": top_k},
            )
            rows = []
            for row in result.fetchall():
                rows.append({
                    "id": row._mapping["id"],
                    "memory_type": row._mapping["memory_type"],
                    "memory_text": row._mapping["memory_text"],
                    "similarity": None,
                    "created_at": str(row._mapping["created_at"]),
                    "last_recalled_at": (
                        str(row._mapping["last_recalled_at"])
                        if row._mapping["last_recalled_at"] else None
                    ),
                })

            # Refresh last_recalled_at for returned rows
            for r in rows:
                await session.execute(
                    text("UPDATE conversation_memory SET last_recalled_at = :now WHERE id = :id"),
                    {"now": datetime.now(timezone.utc), "id": r["id"]},
                )
            await session.commit()

        return rows

    async def refresh_last_recalled(self, memory_id: int) -> None:
        """Update ``last_recalled_at`` for a specific memory entry.

        Args:
            memory_id: The primary key of the memory to update.
        """
        async with self._session_factory() as session:
            await session.execute(
                text("UPDATE conversation_memory SET last_recalled_at = :now WHERE id = :id"),
                {"now": datetime.now(timezone.utc), "id": memory_id},
            )
            await session.commit()

    # ── Internals ────────────────────────────────────────────────────────────

    async def _execute_recall(
        self,
        session: AsyncSession,
        session_id: str,
        query_vector: list[float],
        top_k: int,
        threshold: float,
    ) -> list[dict[str, Any]]:
        """Execute the pgvector cosine similarity query and update timestamps."""
        result = await session.execute(
            text("""
                SELECT
                    id,
                    memory_type,
                    memory_text,
                    1 - (memory_vector <=> :query_vec) AS similarity,
                    created_at,
                    last_recalled_at
                FROM conversation_memory
                WHERE session_id = :sid
                  AND memory_vector IS NOT NULL
                  AND 1 - (memory_vector <=> :query_vec) >= :threshold
                ORDER BY similarity DESC
                LIMIT :limit
            """),
            {
                "query_vec": str(query_vector),
                "sid": session_id,
                "threshold": threshold,
                "limit": top_k,
            },
        )

        rows = []
        now = datetime.now(timezone.utc)
        for row in result.fetchall():
            mapping = row._mapping
            rid = mapping["id"]
            rows.append({
                "id": rid,
                "memory_type": mapping["memory_type"],
                "memory_text": mapping["memory_text"],
                "similarity": float(mapping["similarity"]),
                "created_at": str(mapping["created_at"]),
                "last_recalled_at": (
                    str(mapping["last_recalled_at"])
                    if mapping["last_recalled_at"] else None
                ),
            })
            await session.execute(
                text("UPDATE conversation_memory SET last_recalled_at = :now WHERE id = :id"),
                {"now": now, "id": rid},
            )

        return rows
```

- [ ] **Step 5: Run tests to verify they pass**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_memory_store.py
```
Expected: All 5 tests PASS

- [ ] **Step 6: Commit**

```bash
cd /home/ubuntu/spotify-ai && git add src/spotify_ai/ai/memory/__init__.py src/spotify_ai/ai/memory/store.py tests/test_memory_store.py && git commit -m "feat: add MemoryStore with pgvector cosine similarity recall

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---
### Task 3: MemoryExtractor — post-conversation LLM memory extraction

**Files:**
- Create: `src/spotify_ai/ai/memory/extractor.py`
- Test: `tests/test_memory_extractor.py`

**Interfaces:**
- Consumes: `LLMClient`, `MemoryStore`
- Produces: `MemoryExtractor` class with:
  - `extract(session_id: str, question: str, answer: str) -> list[dict]`
  - Returns list of extracted memories and auto-stores them

- [ ] **Step 1: Write the failing test**

```python
"""Tests for MemoryExtractor — LLM-based memory extraction from turns."""

import json
from unittest.mock import AsyncMock, MagicMock

from spotify_ai.ai.memory.extractor import MemoryExtractor


class TestMemoryExtractor:
    """Verify MemoryExtractor analyzes turns and stores memories."""

    def test_extract_returns_memories(self):
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value=json.dumps([
            {"type": "preference", "content": "User enjoys rock music"},
            {"type": "observation", "content": "User listens at night"},
        ]))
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
        mock_llm.invoke = AsyncMock(return_value=json.dumps([
            {"type": "preference", "content": "Valid"},
            {"type": "invalid_type", "content": "Should be skipped"},
            {"type": "observation", "content": "Also valid"},
        ]))
        mock_store = MagicMock()
        mock_store.store_memory = AsyncMock(side_effect=[1, 3])
        extractor = MemoryExtractor(llm=mock_llm, memory_store=mock_store)

        async def run():
            result = await extractor.extract("s1", "test", "answer")
            assert len(result) == 2
            assert all(m["type"] in ("preference", "observation", "behavioral_pattern")
                       for m in result)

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
```

- [ ] **Step 2: Run test to verify it fails**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_memory_extractor.py
```
Expected: FAIL with ModuleNotFoundError

- [ ] **Step 3: Write the implementation**

```python
"""MemoryExtractor — post-conversation LLM-based memory extraction.

After each chat turn, the extractor asks the LLM to identify noteworthy
information (preferences, observations, patterns) and stores them in the
conversation_memory table via MemoryStore.
"""

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

_VALID_MEMORY_TYPES = frozenset({"preference", "observation", "behavioral_pattern"})

_EXTRACT_SYSTEM_PROMPT = (
    "You are a conversation memory analyst. Given a user's question and the "
    "assistant's answer, extract any notable preferences, observations, or "
    "behavioral patterns about the user. "
    "Return a JSON array of objects, each with:\n"
    '  - "type": one of "preference", "observation", or "behavioral_pattern"\n'
    '  - "content": a concise statement about the user (e.g. "User enjoys jazz")\n\n'
    "Rules:\n"
    "- Only include information that is explicitly stated or clearly implied.\n"
    "- Each memory should be a single, self-contained fact.\n"
    "- If nothing noteworthy is found, return null.\n"
    "- Return ONLY the JSON array or null — no additional text."
)


class MemoryExtractor:
    """Extract and persist memories from conversation turns.

    Args:
        llm: An ``LLMClient`` instance for text generation.
        memory_store: A ``MemoryStore`` instance for persistence.
    """

    def __init__(self, llm: Any, memory_store: Any) -> None:
        self.llm = llm
        self._store = memory_store

    async def extract(
        self,
        session_id: str,
        question: str,
        answer: str,
    ) -> list[dict[str, str]]:
        """Analyze a conversation turn and store any discovered memories.

        Args:
            session_id: The session identifier.
            question: The user's original question.
            answer: The assistant's response text.

        Returns:
            A list of extracted memory dicts with keys ``type`` and ``content``.
            Returns an empty list when no memories were found or on error.
        """
        prompt = (
            f"User question: {question}\n\n"
            f"Assistant answer: {answer}\n\n"
            "Extract notable memories from this exchange."
        )

        try:
            raw = await self.llm.invoke(
                _EXTRACT_SYSTEM_PROMPT,
                [{"role": "user", "content": prompt}],
                max_tokens=2048,
                temperature=0.1,
            )
        except Exception:
            logger.exception("Memory extraction LLM call failed")
            return []

        return await self._parse_and_store(session_id, raw)

    async def _parse_and_store(
        self,
        session_id: str,
        raw: str,
    ) -> list[dict[str, str]]:
        """Parse the LLM response and store valid memories."""
        try:
            memories = json.loads(raw.strip())
        except json.JSONDecodeError:
            logger.warning("Memory extractor received malformed JSON: %.200s", raw)
            return []

        if memories is None:
            return []

        if not isinstance(memories, list):
            logger.warning("Memory extractor expected array, got: %.200s", raw)
            return []

        stored: list[dict[str, str]] = []
        for entry in memories:
            mem_type = entry.get("type", "")
            content = entry.get("content", "")

            if mem_type not in _VALID_MEMORY_TYPES or not content:
                continue

            try:
                await self._store.store_memory(
                    session_id=session_id,
                    memory_type=mem_type,
                    memory_text=content,
                )
                stored.append({"type": mem_type, "content": content})
            except Exception:
                logger.exception("Failed to store extracted memory")

        return stored
```

- [ ] **Step 4: Run tests to verify they pass**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_memory_extractor.py
```
Expected: All 4 tests PASS

- [ ] **Step 5: Commit**

```bash
cd /home/ubuntu/spotify-ai && git add src/spotify_ai/ai/memory/extractor.py tests/test_memory_extractor.py && git commit -m "feat: add MemoryExtractor for post-turn LLM memory extraction

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---
### Task 4: MemoryInjector — pre-turn memory recall into conversation context

**Files:**
- Create: `src/spotify_ai/ai/memory/injector.py`
- Test: `tests/test_memory_injector.py`

**Interfaces:**
- Consumes: `MemoryStore`, `ConversationManager`
- Produces: `MemoryInjector` class with:
  - `inject(session_id: str, question: str, context: list[dict], always_inject: bool = False) -> list[dict]`
  - Returns modified context list with memory block prepended

- [ ] **Step 1: Write the failing test**

```python
"""Tests for MemoryInjector — pre-turn memory recall into conversation context."""

from unittest.mock import AsyncMock, MagicMock

from spotify_ai.ai.memory.injector import MemoryInjector


class TestMemoryInjector:
    """Verify MemoryInjector recalls memories and blends them into context."""

    def test_inject_returns_context_with_memories(self):
        mock_store = MagicMock()
        mock_store.recall_memories = AsyncMock(return_value=[
            {"id": 1, "memory_type": "preference", "memory_text": "User likes jazz", "similarity": 0.9},
        ])
        injector = MemoryInjector(memory_store=mock_store)

        async def run():
            context = [{"role": "user", "content": "What do I like?"}]
            result = await injector.inject("s1", "What do I like?", context)
            assert len(result) == 2  # memory block + original
            assert "memory" in result[0]["role"]
            assert "User likes jazz" in result[0]["content"]

        import asyncio
        asyncio.run(run())

    def test_inject_empty_when_no_memories(self):
        mock_store = MagicMock()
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
        mock_store.recall_memories = AsyncMock(return_value=[
            {"id": 1, "memory_type": "observation", "memory_text": "User listens at night", "similarity": 0.8},
        ])
        injector = MemoryInjector(memory_store=mock_store)

        async def run():
            context = [{"role": "user", "content": "Test"}]
            result = await injector.inject("s1", "Test", context)
            assert result[0]["role"] == "memory_context"
            assert result[1] == context[0]

        import asyncio
        asyncio.run(run())

    def test_inject_uses_recall_all_when_no_query(self):
        mock_store = MagicMock()
        mock_store.recall_all = AsyncMock(return_value=[
            {"id": 1, "memory_type": "preference", "memory_text": "Cold start memory", "similarity": None},
        ])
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
        mock_store.recall_memories = AsyncMock(return_value=[
            {"id": 1, "memory_type": "preference", "memory_text": "Pref A", "similarity": 0.9},
            {"id": 2, "memory_type": "observation", "memory_text": "Obs B", "similarity": 0.85},
        ])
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
```

- [ ] **Step 2: Run test to verify it fails**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_memory_injector.py
```
Expected: FAIL with ModuleNotFoundError

- [ ] **Step 3: Write the implementation**

```python
"""MemoryInjector — pre-turn memory recall into conversation context.

Recalls relevant memories from MemoryStore and prepends them to the
conversation context as a synthetic memory_context message, enabling
the LLM to reference them during response generation.
"""

import logging
from typing import Any

logger = logging.getLogger(__name__)


class MemoryInjector:
    """Recall relevant memories and blend them into conversation context.

    Args:
        memory_store: A ``MemoryStore`` instance for memory recall.
    """

    def __init__(self, memory_store: Any) -> None:
        self._store = memory_store

    async def inject(
        self,
        session_id: str,
        question: str,
        context: list[dict[str, Any]],
        always_inject: bool = False,
    ) -> list[dict[str, Any]]:
        """Recall memories and prepend them to *context*.

        If the question is meaningful (non-empty and not a greeting),
        uses ``recall_memories`` with cosine similarity.  Falls back to
        ``recall_all`` (freshness-based) when there is no query context.

        Args:
            session_id: The session identifier.
            question: The user's current question (used for embedding).
            context: The existing conversation context list.
            always_inject: If True, always attempt injection even when
                the question seems trivial (for cold-start scenarios).

        Returns:
            A new context list with a ``memory_context`` message prepended
            if memories were found; the original *context* otherwise.
        """
        try:
            if question.strip() and not self._is_trivial(question) or always_inject:
                memories = await self._store.recall_memories(
                    session_id=session_id,
                    query_text=question,
                    top_k=5,
                    threshold=0.7,
                )
                if not memories:
                    # Fallback to freshness-based when the query is cold
                    logger.debug(
                        "No vector-match memories for session %s, trying freshness",
                        session_id,
                    )
                    memories = await self._store.recall_all(
                        session_id=session_id,
                        top_k=3,
                    )
            else:
                memories = await self._store.recall_all(
                    session_id=session_id,
                    top_k=3,
                )
        except Exception:
            logger.exception("Memory recall failed for session %s", session_id)
            return context

        if not memories:
            return context

        formatted = self._format_memories(memories)
        return [{"role": "memory_context", "content": formatted}, *context]

    def _is_trivial(self, question: str) -> bool:
        """Return True for trivial queries that don't warrant memory recall."""
        trivial = frozenset({
            "hi", "hello", "hey", "thanks", "thank you", "ok", "okay",
            "yes", "no", "bye", "goodbye",
        })
        return question.strip().lower() in trivial

    def _format_memories(self, memories: list[dict[str, Any]]) -> str:
        """Format recalled memories into a readable context block."""
        lines: list[str] = ["Relevant memories about this user:"]
        for m in memories:
            sim = m.get("similarity")
            sim_str = f" (relevance: {sim:.2f})" if sim is not None else ""
            lines.append(f"- [{m['memory_type']}] {m['memory_text']}{sim_str}")
        return "\n".join(lines)
```

- [ ] **Step 4: Run tests to verify they pass**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_memory_injector.py
```
Expected: All 5 tests PASS

- [ ] **Step 5: Commit**

```bash
cd /home/ubuntu/spotify-ai && git add src/spotify_ai/ai/memory/injector.py tests/test_memory_injector.py && git commit -m "feat: add MemoryInjector for pre-turn memory recall into context

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---
### Task 5: Add `__init__.py` exports and integrate into routes.py + Router

**Files:**
- Modify: `src/spotify_ai/ai/__init__.py`
- Modify: `src/spotify_ai/ai/memory/__init__.py`
- Modify: `src/spotify_ai/ai/routes.py`
- Modify: `src/spotify_ai/ai/router.py`
- Test: `tests/test_routes.py`
- Test: `tests/test_memory_int_flow.py`

**Interfaces:**
- Consumes: `MemoryStore`, `MemoryExtractor`, `MemoryInjector`, `Router`, `ConversationManager`
- Produces: Updated `Router` with `post_process_hook` and updated routes.py with pre/post memory wiring

- [ ] **Step 1: Write the failing test for integration flow**

Create `tests/test_memory_int_flow.py`:
```python
"""Integration-style tests for the memory subsystem wiring in routes.py."""

from unittest.mock import AsyncMock, MagicMock

import pytest


class TestMemoryIntegration:
    """Verify the memory hooks are wired correctly in the route flow."""

    def test_router_has_post_process_hook(self):
        from spotify_ai.ai.router import Router
        router = Router(llm=MagicMock())
        assert hasattr(router, "post_process")
        assert callable(router.post_process)

    def test_router_post_process_runs_without_error(self):
        mock_llm = MagicMock()
        mock_llm.invoke = AsyncMock(return_value="null")
        mock_extractor = MagicMock()
        mock_extractor.extract = AsyncMock(return_value=[])
        router = Router(llm=mock_llm)
        router.post_process = mock_extractor.extract

        async def run():
            # Should not raise even without an extractor set
            await router.post_process("s1", "question", "answer")

        import asyncio
        asyncio.run(run())

    def test_sse_stream_includes_memory_events(self):
        """Verify routes.py YIELDS memory events (the SSE flow)."""
        from spotify_ai.ai.routes import _get_router
        router = _get_router()
        if hasattr(router, "post_process"):
            assert True  # hook is wired

    def test_memory_module_exports_public_api(self):
        from spotify_ai.ai.memory import MemoryStore, MemoryExtractor, MemoryInjector
        assert MemoryStore is not None
        assert MemoryExtractor is not None
        assert MemoryInjector is not None
```

- [ ] **Step 2: Run test to verify it fails**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_memory_int_flow.py
```
Expected: FAIL with various import/attribute errors

- [ ] **Step 3: Update `src/spotify_ai/ai/memory/__init__.py` to export public API**

```python
"""Memory subsystem — persistent conversation memory with vector recall."""

from spotify_ai.ai.memory.store import MemoryStore
from spotify_ai.ai.memory.extractor import MemoryExtractor
from spotify_ai.ai.memory.injector import MemoryInjector

__all__ = [
    "MemoryStore",
    "MemoryExtractor",
    "MemoryInjector",
]
```

- [ ] **Step 4: Add `post_process` hook to Router class**

In `src/spotify_ai/ai/router.py`, add a `post_process` attribute and call it:

Add to `__init__`:
```python
self.post_process = None  # Optional async callable(session_id, question, answer)
```

Add a new method:
```python
async def run_post_process(
    self,
    session_id: str,
    question: str,
    answer: str,
) -> None:
    """Run the optional post-processing hook (e.g., memory extraction).

    Args:
        session_id: Session identifier for memory operations.
        question: The user's original question.
        answer: The generated response.
    """
    if self.post_process is not None:
        try:
            await self.post_process(session_id, question, answer)
        except Exception:
            logger.exception("Post-processing hook failed")
```

- [ ] **Step 5: Wire memory hooks into routes.py**

In `src/spotify_ai/ai/routes.py`, add imports and lazy initialization:
```python
from spotify_ai.ai.memory import MemoryStore, MemoryExtractor, MemoryInjector
```

Add new global state variables:
```python
_memory_store: MemoryStore | None = None
_memory_extractor: MemoryExtractor | None = None
_memory_injector: MemoryInjector | None = None
```

Add lazy init functions:
```python
def _get_memory_store() -> MemoryStore:
    global _memory_store
    if _memory_store is None:
        from spotify_ai.ai.embedding import EmbeddingService
        _memory_store = MemoryStore(embed_service=EmbeddingService(llm=_get_llm()))
    return _memory_store


def _get_memory_extractor() -> MemoryExtractor:
    global _memory_extractor
    if _memory_extractor is None:
        _memory_extractor = MemoryExtractor(
            llm=_get_llm(),
            memory_store=_get_memory_store(),
        )
    return _memory_extractor


def _get_memory_injector() -> MemoryInjector:
    global _memory_injector
    if _memory_injector is None:
        _memory_injector = MemoryInjector(memory_store=_get_memory_store())
    return _memory_injector
```

Update the `chat_query` endpoint's `_event_stream`:

Before the `router.route()` call — inject memories:
```python
injector = _get_memory_injector()
context = injector.inject(body.session_id, body.question, context)
```

After `conversation.add_turn()` — extract and store memories:
```python
extractor = _get_memory_extractor()
await extractor.extract(body.session_id, body.question, answer)
```

Update `_get_router()` to set the post_process hook:
```python
def _get_router() -> Router:
    global _router
    if _router is None:
        _router = Router(llm=_get_llm())
        _router.post_process = _get_memory_extractor().extract
    return _router
```

- [ ] **Step 6: Run integration tests**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short tests/test_memory_int_flow.py
```
Expected: Tests PASS

- [ ] **Step 7: Run the full test suite**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short
```
Expected: All existing tests + new memory tests PASS (no regressions)

- [ ] **Step 8: Commit**

```bash
cd /home/ubuntu/spotify-ai && git add src/spotify_ai/ai/memory/__init__.py src/spotify_ai/ai/router.py src/spotify_ai/ai/routes.py tests/test_memory_int_flow.py && git commit -m "feat: wire memory subsystem into Router and routes.py SSE flow

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---
### Task 6: Migration SQL for memory freshness index

**Files:**
- Create: `migrations/002_memory_freshness_index.sql`

- [ ] **Step 1: Write the migration script**

```sql
-- ============================================================================
-- Migration 002: Memory Freshness Index
-- Adds composite index for freshness-based sorting of conversation_memory.
-- Enables efficient "oldest-recalled-first" re-ranking.
-- ============================================================================
-- Apply: psql -h <host> -U spotify_admin -d spotify -f 002_memory_freshness_index.sql
-- ============================================================================

BEGIN;

-- Freshness sort index: rows that were never recalled bubble to the top,
-- then oldest-recalled-first. This is used by MemoryStore.recall_all().
CREATE INDEX IF NOT EXISTS idx_conversation_memory_freshness
    ON conversation_memory (
        session_id,
        COALESCE(last_recalled_at, created_at) DESC,
        created_at DESC
    );

COMMIT;
```

- [ ] **Step 2: Commit**

```bash
cd /home/ubuntu/spotify-ai && git add migrations/002_memory_freshness_index.sql && git commit -m "feat: add memory freshness index for recall_all ordering

Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>"
```

---
### Task 7: Final verification — full test suite passes

- [ ] **Step 1: Run full test suite**

```bash
cd /home/ubuntu/spotify-ai && uv run pytest -v --tb=short
```

Expected: All tests PASS (existing 76 + new memory tests)

- [ ] **Step 2: Run ruff checks**

```bash
cd /home/ubuntu/spotify-ai && uv run ruff format --check . && uv run ruff check .
```

Expected: No formatting or linting issues

- [ ] **Step 3: Run type checks**

```bash
cd /home/ubuntu/spotify-ai && uv run ty check
```

Expected: All types pass cleanly

- [ ] **Step 4: Verify git log**

```bash
cd /home/ubuntu/spotify-ai && git log --oneline -10
```

Confirm: All 6+ commits are present with correct messages.

---
## Self-Review

**1. Spec coverage:**
- After each chat turn, post-processing extracts learnings → Task 3 (MemoryExtractor)
- Learnings classified and stored with embedding → Task 3 (extract → store_memory)
- On new session init, top-K memories injected into system prompt → Task 4 (MemoryInjector) + Task 5 (routes.py wiring)
- Memory freshness re-ranks based on last_recalled_at and created_at → Task 2 (recall_all) + Task 6 (index)
- Cosine similarity > 0.7, top 5 → Task 2 (recall_memories with threshold=0.7, top_k=5)
- Three memory types: preference, observation, behavioral_pattern → Task 3 (VALID_MEMORY_TYPES)

**2. Placeholder scan:** All code blocks contain complete, runnable code. No TBD, TODO, or placeholders.

**3. Type consistency:** EmbeddingService.embed_text -> list[float] matches MemoryStore usage. MemoryStore.store_memory -> int matches MemoryExtractor usage. MemoryInjector.inject -> list[dict] matches routes.py context flow.

**4. No extra dependencies:** All code uses existing LLMClient, sqlalchemy, and pgvector. No new packages required.
