"""MemoryStore — async CRUD for conversation_memory with pgvector similarity search."""

import logging
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.ai.memory.provenance import (
    GLOBAL_SESSION_ID,
    MemoryProvenance,
    ProvenanceError,
    insert_provenance,
    provenance_for,
    provenance_rows,
)
from spotify_ai.ai.memory.lifecycle import (
    DEFAULT_IMPORTANCE,
    MERGE_IMPORTANCE_BUMP,
    read_retired,
)
from spotify_ai.ai.memory.retrieval import DEFAULT_TOP_K, HybridRetriever

logger = logging.getLogger(__name__)


def _is_missing_ledger(exc: BaseException) -> bool:
    """Whether *exc* says the lifecycle ledger is not in this database.

    Two conditions, both required: the failure must *be* a missing-object error,
    and it must name the ledger or its schema.  Naming alone is far too weak — a
    check-constraint or foreign-key violation mentions ``memory_entry`` too, and
    treating that as "migration not applied" would latch the flag on and stop
    merging for the life of the process, which is the opposite of a missing table's
    bounded, honest degradation.

    Two drivers, two spellings — ``asyncpg`` raises ``UndefinedTableError``,
    ``psycopg2`` an ``InvalidSchemaName``/``UndefinedTable`` with the driver's own
    names in the message — so this matches on what the message says rather than on
    a driver class the deployment happens to use.  Both the table
    (``relation "lifecycle.memory_entry" does not exist``, 022 unapplied) and the
    schema (``schema "lifecycle" does not exist``, 021 also unapplied) count: both
    mean the ledger cannot be read.
    """
    message = str(exc).lower()
    missing = (
        "does not exist" in message
        or "undefinedtable" in message
        or "undefined_object" in message
    )
    if not missing:
        return False
    return "memory_entry" in message or "lifecycle" in message


#: Recall is scoped to a session, plus this one: the session every memory
#: written back from the owner's own activity is filed under (F-9).  A fact
#: learned from an ingest run or a taste signal is not the property of the turn
#: that happened to recall it, so it answers for every session.  Keeping it as
#: one *named* session rather than dropping the filter keeps recall's contract —
#: "what this conversation knows" — intact.  F-5 fused two ranked lanes *inside*
#: this scope; which memories belong to a conversation is an ownership question
#: and ranking does not answer it, so the scope survived the item unchanged.
_SESSION_SCOPE = "session_id IN (:sid, :global_sid)"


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
        retriever: HybridRetriever | None = None,
    ) -> None:
        """Initialise the store.

        Args:
            embed_service: An ``EmbeddingService`` instance for vector generation.
            session_factory: Optional async session factory. Defaults to
                ``async_session_factory`` from ``spotify_ai.db.session``.
            retriever: The hybrid retriever ``recall_hybrid`` uses (F-5).
                Defaults to a :class:`HybridRetriever` with the shipped tuning;
                injectable so a test can drive the store with a stub.
        """
        self._embed = embed_service
        if session_factory is None:
            from spotify_ai.db.session import async_session_factory

            session_factory = async_session_factory
        self._session_factory: Callable[[], Any] = session_factory
        #: Set when the database turns out to have no lifecycle ledger (migration
        #: 022 not applied — the state of the live database when F-10 landed).  A
        #: schema fact, not a transient error, so the lookup is skipped for the
        #: life of the process instead of re-running a failing query on every
        #: write: without the ledger, memories simply do not consolidate, which is
        #: exactly the pre-F-10 behaviour.
        self._merge_ledger_missing = False
        self._retriever = retriever or HybridRetriever()

    # ── Public API ──────────────────────────────────────────────────────────

    async def store_memory(
        self,
        session_id: str,
        memory_type: str,
        memory_text: str,
        *,
        provenance: MemoryProvenance,
        sentiment_score: float | None = None,
        mood_tag: str | None = None,
        mirror_to_hindsight: bool = False,
    ) -> int:
        """Store a new memory, with the provenance that explains it.

        The memory row and its provenance row are written in one transaction
        (F-9): a memory that cannot say where it came from is not written at
        all, which is why *provenance* is a required keyword argument rather
        than an optional one.  There is deliberately no default.

        Args:
            session_id: The conversation session identifier, or
                ``GLOBAL_SESSION_ID`` for a memory observed outside a chat.
            memory_type: One of ``preference``, ``observation``,
                ``behavioral_pattern``, ``sentimental``.
            memory_text: The natural-language memory content.
            provenance: Where this memory came from — source, observed_at and
                confidence.  :class:`ProvenanceError` when it is not one.
            sentiment_score: Optional sentiment score 0-1 (- =negative,
                0.5 =neutral, + =positive).
            mood_tag: Optional mood label (happy, sad, etc.).

        Returns:
            The auto-generated primary key of the new row.

        Raises:
            ProvenanceError: If *provenance* is missing or incomplete.
        """
        if not isinstance(provenance, MemoryProvenance):
            raise ProvenanceError(
                "store_memory needs a MemoryProvenance — a memory without a "
                "source, an observed_at and a confidence cannot be checked"
            )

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
            memory_id = int(result.scalar_one())
            # Same transaction on purpose: the memory and its provenance commit
            # together, so a crash cannot leave one without the other.
            await insert_provenance(
                session,
                memory_id=memory_id,
                memory_type=memory_type,
                session_id=session_id,
                provenance=provenance,
            )
            # Migration 024 · record per-memory vector & Hindsight sync state
            # inside a nested savepoint so unit tests without the lifecycle
            # schema never fail a memory write.
            try:
                async with session.begin_nested():
                    await session.execute(
                        text("""
                            INSERT INTO lifecycle.hindsight_sync_state
                                (memory_id, sync_status, vector_ready, last_synced_at, updated_at)
                            VALUES (:mid, :status, :vready, NULL, :now)
                            ON CONFLICT (memory_id) DO UPDATE SET
                                vector_ready = EXCLUDED.vector_ready,
                                updated_at = EXCLUDED.updated_at
                        """),
                        {
                            "mid": memory_id,
                            "status": "pending"
                            if mirror_to_hindsight
                            else "local_only",
                            "vready": bool(vector),
                            "now": now,
                        },
                    )
            except Exception:  # noqa: BLE001 — fail open if migration 024 not yet applied
                pass
            await session.commit()
            return memory_id

    async def record_hindsight_delivery(self, memory_id: int, *, success: bool) -> None:
        """Record the remote retention outcome independently of embedding."""
        try:
            async with self._session_factory() as session:
                await session.execute(
                    text("""
                        UPDATE lifecycle.hindsight_sync_state
                        SET sync_status = :status,
                            last_synced_at = CASE
                                WHEN :success THEN now()
                                ELSE last_synced_at
                            END,
                            last_error = :error,
                            updated_at = now()
                        WHERE memory_id = :mid
                    """),
                    {
                        "mid": memory_id,
                        "status": "synced" if success else "failed",
                        "success": success,
                        "error": None if success else "Hindsight retain failed",
                    },
                )
                await session.commit()
        except Exception:  # noqa: BLE001
            logger.warning(
                "Could not record Hindsight delivery for memory %s",
                memory_id,
                exc_info=True,
            )

    async def find_by_key(self, key: str) -> list[dict[str, Any]]:
        """The live memories that could be the fact *key* names (roadmap F-10).

        Two sources and one rule.  Rows whose ledger row carries the key are
        matched by it; rows written *before* F-10 have no key stored, so they are
        returned as candidates of the same type and their identity is computed from
        their text — by the same :func:`spotify_ai.ai.memory.lifecycle.dedupe_key`
        the write path uses, inside
        :func:`spotify_ai.ai.memory.lifecycle.merge_target`, which is what decides.
        An old memory is therefore recognised as the same fact it always was,
        instead of being duplicated once more the next time it is stated.

        Retirement is F-11's flag and lives outside this table, so the rows are
        annotated with it here rather than filtered here: the decision belongs to
        :func:`spotify_ai.ai.memory.lifecycle.merge_target`, which is the one place
        that knows a retired row must not absorb a new statement.  A bounded
        ``LIMIT`` keeps the lookup from reading a whole history to answer a
        question about one fact.

        A lookup that cannot run never damages the write it was trying to
        optimise: the session is rolled back before returning, so a caller sharing
        one connection is not left with an aborted transaction, and the caller
        reads ``[]`` — no candidates — which is the pre-F-10 behaviour of writing a
        new row.  When the *reason* is that the ledger does not exist (migration 022
        not applied), the fact is remembered and the query is not attempted again.
        """
        if not key or self._merge_ledger_missing:
            return []
        memory_type = key.split(":", 1)[0]
        async with self._session_factory() as session:
            try:
                rows = (
                    (
                        await session.execute(
                            text("""
                                SELECT m.id, m.memory_type, m.memory_text,
                                       e.superseded_by, e.dedupe_key
                                FROM conversation_memory m
                                LEFT JOIN lifecycle.memory_entry e
                                       ON e.memory_id = m.id
                                WHERE e.superseded_by IS NULL
                                  AND (e.dedupe_key = :key
                                       OR (e.dedupe_key IS NULL
                                           AND m.memory_type = :mtype))
                                ORDER BY m.id
                                LIMIT 200
                            """),
                            {"key": key, "mtype": memory_type},
                        )
                    )
                    .mappings()
                    .all()
                )
                retired = await read_retired(session)
            except Exception as exc:  # noqa: BLE001 — see the docstring
                with suppress(Exception):
                    await session.rollback()
                if _is_missing_ledger(exc):
                    self._merge_ledger_missing = True
                    logger.warning(
                        "memory.merge disabled: %s has no lifecycle ledger "
                        "(migration 022 not applied) — memories will not merge "
                        "until it is",
                        self.__class__.__name__,
                    )
                else:
                    logger.warning(
                        "memory.merge lookup failed for key=%s; writing a new row",
                        key,
                        exc_info=True,
                    )
                return []
        return [
            {**dict(row), "retired_at": retired.get(int(row["id"]))} for row in rows
        ]

    async def merge_memory(
        self,
        memory_id: int,
        *,
        key: str | None = None,
        memory_text: str | None = None,
        sentiment_score: float | None = None,
        mood_tag: str | None = None,
        at: datetime | None = None,
    ) -> int:
        """Restate an existing memory: stamp it, count it, never twin it (F-10).

        The same fact stated again is *evidence*, so the ledger row is created if
        this memory has none yet and updated if it has: importance rises by
        :data:`spotify_ai.ai.memory.lifecycle.MERGE_IMPORTANCE_BUMP` (capped at 1),
        ``merge_count`` increments, and ``last_evidence_at`` moves to now — the
        clock :func:`spotify_ai.ai.memory.lifecycle.decayed_importance` reads, so a
        memory the owner keeps restating does not decay out from under them.

        The memory's own words are brought up to date (its sentiment and mood with
        them) but the embedding is deliberately **not** recomputed.  A merge only
        happens when :func:`dedupe_key` says the statements are the same fact, so
        the wording differs at most in case, spacing and trailing punctuation — the
        stored vector still describes what the row says, and re-embedding on every
        restatement would spend a model call to represent a string that means the
        same thing.

        Returns the memory id, so the caller can log which row absorbed the
        restatement.
        """
        now = at or datetime.now(UTC)
        async with self._session_factory() as session:
            await session.execute(
                text("""
                    UPDATE conversation_memory
                    SET memory_text = COALESCE(:text, memory_text),
                        sentiment_score = COALESCE(:score, sentiment_score),
                        mood_tag = COALESCE(:mood, mood_tag)
                    WHERE id = :id
                """),
                {
                    "id": memory_id,
                    "text": memory_text,
                    "score": sentiment_score,
                    "mood": mood_tag,
                },
            )
            await session.execute(
                text("""
                    INSERT INTO lifecycle.memory_entry
                        (memory_id, dedupe_key, importance, merge_count,
                         last_evidence_at, updated_at)
                    VALUES (:id, :key, :start, 1, :now, :now)
                    ON CONFLICT (memory_id) DO UPDATE
                    SET dedupe_key = COALESCE(
                            EXCLUDED.dedupe_key, lifecycle.memory_entry.dedupe_key
                        ),
                        importance = LEAST(
                            1.0,
                            lifecycle.memory_entry.importance
                            + :bump
                        ),
                        merge_count = lifecycle.memory_entry.merge_count + 1,
                        last_evidence_at = EXCLUDED.last_evidence_at,
                        updated_at = EXCLUDED.updated_at
                """),
                {
                    "id": memory_id,
                    "key": key,
                    "start": min(1.0, DEFAULT_IMPORTANCE + MERGE_IMPORTANCE_BUMP),
                    "bump": MERGE_IMPORTANCE_BUMP,
                    "now": now,
                },
            )
            await session.commit()
        return memory_id

    async def provenance_for(self, memory_id: int) -> dict[str, Any] | None:
        """The provenance row for one memory (``None`` when it has none)."""
        async with self._session_factory() as session:
            return await provenance_for(session, memory_id)

    async def write_back_rows(self, limit: int = 100) -> list[dict[str, Any]]:
        """The newest write-back records, each carrying its provenance."""
        async with self._session_factory() as session:
            return await provenance_rows(session, limit=limit)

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

    async def recall_hybrid(
        self,
        session_id: str,
        query_text: str,
        top_k: int = DEFAULT_TOP_K,
        *,
        candidate_k: int | None = None,
        threshold: float | None = None,
    ) -> list[dict[str, Any]]:
        """Recall memories by hybrid retrieval — Postgres FTS + pgvector (F-5).

        Embeds *query_text*, runs both lanes, fuses them by reciprocal rank and
        reranks the fused candidates (see
        :mod:`spotify_ai.ai.memory.retrieval`), then stamps ``last_recalled_at``
        on what it returns — the retrieval itself is read-only, so the freshness
        ordering stays the store's job.

        The embedding is best-effort by design: if the embedder is down the
        lexical lane still answers, which is strictly more than the vector-only
        path could do.  A recall that returned nothing because one of its two
        lanes was unavailable would be the wrong failure.

        Args:
            session_id: The conversation's session (plus the global one).
            query_text: The user's question.
            top_k: Maximum number of results (default 5).
            candidate_k: How deep each lane reads before fusion.
            threshold: Optional cosine floor on the vector lane alone.  ``None``
                (default) applies none.

        Returns:
            Memory dicts as ``recall_memories`` returns them, plus the
            retrieval's fields: ``vector_rank``, ``lexical_rank``, ``lanes``,
            ``rrf_score``, ``fusion``, ``coverage``, ``recency`` and ``score``.
        """
        query_vector: list[float] | None
        try:
            query_vector = await self._embed.embed_text(query_text)
        except Exception:
            logger.exception(
                "Query embedding failed; recalling through the lexical lane alone"
            )
            query_vector = None

        async with self._session_factory() as session:
            rows = await self._retriever.recall(
                session,
                session_id=session_id,
                query_text=query_text,
                query_vector=query_vector,
                top_k=top_k,
                candidate_k=candidate_k,
                threshold=threshold,
            )
            await _touch_rows(rows, session)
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
                text(f"""
                    SELECT
                        id,
                        memory_type,
                        memory_text,
                        created_at,
                        last_recalled_at,
                        sentiment_score,
                        mood_tag
                    FROM conversation_memory
                    WHERE {_SESSION_SCOPE}
                    ORDER BY
                        COALESCE(last_recalled_at, created_at) DESC,
                        created_at DESC
                    LIMIT :limit
                """),
                {
                    "sid": session_id,
                    "global_sid": GLOBAL_SESSION_ID,
                    "limit": top_k,
                },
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
                text(f"""
                    SELECT
                        id,
                        memory_type,
                        memory_text,
                        created_at,
                        last_recalled_at,
                        sentiment_score,
                        mood_tag
                    FROM conversation_memory
                    WHERE {_SESSION_SCOPE}
                      AND mood_tag = ANY(:moods)
                    ORDER BY
                        COALESCE(last_recalled_at, created_at) DESC,
                        created_at DESC
                    LIMIT :limit
                """),
                {
                    "sid": session_id,
                    "global_sid": GLOBAL_SESSION_ID,
                    "moods": mood_tags,
                    "limit": top_k,
                },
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
                text(f"""
                    SELECT
                        id,
                        memory_type,
                        memory_text,
                        created_at,
                        last_recalled_at,
                        sentiment_score,
                        mood_tag
                    FROM conversation_memory
                    WHERE {_SESSION_SCOPE}
                      AND sentiment_score IS NOT NULL
                      AND (sentiment_score <= :lower OR sentiment_score >= :upper)
                    ORDER BY
                        ABS(sentiment_score - 0.5) DESC,
                        COALESCE(last_recalled_at, created_at) DESC
                    LIMIT :limit
                """),
                {
                    "sid": session_id,
                    "global_sid": GLOBAL_SESSION_ID,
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
            text(f"""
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
                WHERE {_SESSION_SCOPE}
                  AND memory_vector IS NOT NULL
                  AND 1 - (memory_vector <=> :query_vec) >= :threshold
                ORDER BY similarity DESC
                LIMIT :limit
            """),
            {
                "query_vec": str(query_vector),
                "sid": session_id,
                "global_sid": GLOBAL_SESSION_ID,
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
