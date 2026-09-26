"""MemoryStore — async CRUD for conversation_memory with pgvector similarity search."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


def _build_plain_rows(result: Any) -> list[dict[str, Any]]:
    """Build memory dicts from a non-vector query result (no similarity column)."""
    rows: list[dict[str, Any]] = []
    for row in result.fetchall():
        mapping = row._mapping
        rows.append(
            {
                "id": mapping["id"],
                "memory_type": mapping["memory_type"],
                "memory_text": mapping["memory_text"],
                "similarity": None,
                "created_at": str(mapping["created_at"]),
                "last_recalled_at": (
                    str(mapping["last_recalled_at"])
                    if mapping["last_recalled_at"]
                    else None
                ),
                "sentiment_score": (
                    float(mapping["sentiment_score"])
                    if mapping["sentiment_score"] is not None
                    else None
                ),
                "mood_tag": mapping["mood_tag"],
            }
        )
    return rows


async def _touch_rows(rows: list[dict[str, Any]], session: AsyncSession) -> None:
    """Update last_recalled_at for every row in the list."""
    now = datetime.now(UTC)
    for r in rows:
        await session.execute(
            text(
                "UPDATE conversation_memory SET last_recalled_at = :now WHERE id = :id"
            ),
            {"now": now, "id": r["id"]},
        )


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
        sentiment_score: float | None = None,
        mood_tag: str | None = None,
    ) -> int:
        """Store a new memory with its embedding vector.

        Args:
            session_id: The conversation session identifier.
            memory_type: One of ``preference``, ``observation``,
                ``behavioral_pattern``.
            memory_text: The natural-language memory content.
            sentiment_score: Optional sentiment score 0-1 (- =negative,
                0.5 =neutral, + =positive).
            mood_tag: Optional mood label (happy, sad, etc.).

        Returns:
            The auto-generated primary key of the new row.
        """
        vector = await self._embed.embed_text(memory_text)
        now = datetime.now(UTC)

        async with self._session_factory() as session:
            result = await session.execute(
                text("""
                    INSERT INTO conversation_memory
                        (session_id, memory_type, memory_text, memory_vector,
                         created_at, sentiment_score, mood_tag)
                    VALUES (:sid, :mtype, :text, :vec, :now,
                            :score, :mood)
                    RETURNING id
                """),
                {
                    "sid": session_id,
                    "mtype": memory_type,
                    "text": memory_text,
                    "vec": str(vector),
                    "now": now,
                    "score": sentiment_score,
                    "mood": mood_tag,
                },
            )
            await session.commit()
            return result.scalar_one()

    async def update_memory_sentiment(
        self,
        memory_id: int,
        sentiment_score: float,
        mood_tag: str,
    ) -> None:
        """Update sentiment_score and mood_tag for an existing memory.

        Args:
            memory_id: The primary key of the memory to update.
            sentiment_score: Score in [0.0, 1.0].
            mood_tag: Mood label.
        """
        async with self._session_factory() as session:
            await session.execute(
                text("""
                    UPDATE conversation_memory
                    SET sentiment_score = :score,
                        mood_tag = :mood
                    WHERE id = :id
                """),
                {"score": sentiment_score, "mood": mood_tag, "id": memory_id},
            )
            await session.commit()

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
            ``similarity``, ``created_at``, ``last_recalled_at``,
            ``sentiment_score``, ``mood_tag``.
        """
        query_vector = await self._embed.embed_text(query_text)

        async with self._session_factory() as session:
            rows = await self._execute_recall(
                session,
                session_id,
                query_vector,
                top_k,
                threshold,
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
                        last_recalled_at,
                        sentiment_score,
                        mood_tag
                    FROM conversation_memory
                    WHERE session_id = :sid
                    ORDER BY
                        COALESCE(last_recalled_at, created_at) DESC,
                        created_at DESC
                    LIMIT :limit
                """),
                {"sid": session_id, "limit": top_k},
            )
            rows = _build_plain_rows(result)
            await _touch_rows(rows, session)
            await session.commit()

        return rows

    async def recall_by_mood(
        self,
        session_id: str,
        mood_tags: list[str],
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        """Recall memories filtered by one or more mood tags.

        Args:
            session_id: Only recall memories for this session.
            mood_tags: Mood labels to filter on (happy, sad, excited, etc.).
            top_k: Maximum number of results (default 5).

        Returns:
            A list of memory dicts filtered by the given mood tags, sorted
            by freshness descending.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                text("""
                    SELECT
                        id,
                        memory_type,
                        memory_text,
                        created_at,
                        last_recalled_at,
                        sentiment_score,
                        mood_tag
                    FROM conversation_memory
                    WHERE session_id = :sid
                      AND mood_tag = ANY(:moods)
                    ORDER BY
                        COALESCE(last_recalled_at, created_at) DESC,
                        created_at DESC
                    LIMIT :limit
                """),
                {"sid": session_id, "moods": mood_tags, "limit": top_k},
            )
            rows = _build_plain_rows(result)
            await _touch_rows(rows, session)
            await session.commit()

        return rows

    async def recall_sentimental(
        self,
        session_id: str,
        top_k: int = 5,
        polarity_threshold: float = 0.3,
    ) -> list[dict[str, Any]]:
        """Recall memories with strong sentiment polarity.

        Returns memories whose sentiment_score deviates from neutral (0.5) by
        at least *polarity_threshold* — strongly positive or strongly negative.

        Args:
            session_id: Only recall memories for this session.
            top_k: Maximum number of results (default 5).
            polarity_threshold: Minimum deviation from 0.5 neutral (default 0.3).

        Returns:
            A list of memory dicts sorted by sentiment strength descending.
        """
        lower = 0.5 - polarity_threshold
        upper = 0.5 + polarity_threshold

        async with self._session_factory() as session:
            result = await session.execute(
                text("""
                    SELECT
                        id,
                        memory_type,
                        memory_text,
                        created_at,
                        last_recalled_at,
                        sentiment_score,
                        mood_tag
                    FROM conversation_memory
                    WHERE session_id = :sid
                      AND sentiment_score IS NOT NULL
                      AND (sentiment_score <= :lower OR sentiment_score >= :upper)
                    ORDER BY
                        ABS(sentiment_score - 0.5) DESC,
                        COALESCE(last_recalled_at, created_at) DESC
                    LIMIT :limit
                """),
                {
                    "sid": session_id,
                    "lower": lower,
                    "upper": upper,
                    "limit": top_k,
                },
            )
            rows = _build_plain_rows(result)
            await _touch_rows(rows, session)
            await session.commit()

        return rows

    async def refresh_last_recalled(self, memory_id: int) -> None:
        """Update ``last_recalled_at`` for a specific memory entry.

        Args:
            memory_id: The primary key of the memory to update.
        """
        async with self._session_factory() as session:
            await session.execute(
                text(
                    "UPDATE conversation_memory SET last_recalled_at = :now WHERE id = :id"
                ),
                {"now": datetime.now(UTC), "id": memory_id},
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
                    last_recalled_at,
                    sentiment_score,
                    mood_tag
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
        now = datetime.now(UTC)
        for row in result.fetchall():
            mapping = row._mapping
            rid = mapping["id"]
            rows.append(
                {
                    "id": rid,
                    "memory_type": mapping["memory_type"],
                    "memory_text": mapping["memory_text"],
                    "similarity": float(mapping["similarity"]),
                    "created_at": str(mapping["created_at"]),
                    "last_recalled_at": (
                        str(mapping["last_recalled_at"])
                        if mapping["last_recalled_at"]
                        else None
                    ),
                    "sentiment_score": (
                        float(mapping["sentiment_score"])
                        if mapping["sentiment_score"] is not None
                        else None
                    ),
                    "mood_tag": mapping["mood_tag"],
                }
            )
            await session.execute(
                text(
                    "UPDATE conversation_memory SET last_recalled_at = :now WHERE id = :id"
                ),
                {"now": now, "id": rid},
            )

        return rows
