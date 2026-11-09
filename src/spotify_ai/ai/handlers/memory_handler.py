"""Handler for storing and recalling user memories."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.ai.memory.provenance import MemoryProvenance, MemorySource
from spotify_ai.ai.memory.scorer import score_memory_text
from spotify_ai.db.session import async_session_factory


class MemoryHandler(HandlerBase):
    """Handle store_memory and recall_memory intents.

    Writes to and reads from the ``conversation_memory`` table.
    The ``_intent`` parameter in ``params`` tells the handler which
    action to take.
    """

    def __init__(self, llm: LLMClient, memory_store: Any | None = None) -> None:
        super().__init__(llm)
        self.memory_store = memory_store

    async def execute(self, params: dict[str, Any]) -> HandlerResult:
        """Execute a memory operation based on ``_intent``.

        Args:
            params: For store: ``content`` (str). For recall: ``question`` (str).
                Both support ``session_id`` (default "default") and
                ``memory_type`` (default "observation"). Pass ``_intent``
                set by the Router.

        Returns:
            A HandlerResult with the memory operation outcome.
        """
        intent_name = params.get("_intent", "store_memory")

        if intent_name == "store_memory":
            return await self._store(params)
        return await self._recall(params)

    async def _store(self, params: dict[str, Any]) -> HandlerResult:
        """Store a new memory entry with computed sentiment and mood."""
        content = params.get("content", "")
        session_id = params.get("session_id", "default")
        memory_type = params.get("memory_type", "observation")

        sentiment_score, mood_tag = score_memory_text(content)

        if self.memory_store is not None:
            observed_at = datetime.now(UTC)
            await self.memory_store.store_memory(
                session_id,
                memory_type,
                content,
                provenance=MemoryProvenance(
                    source=MemorySource.CHAT,
                    observed_at=observed_at,
                    confidence=0.9,
                    rule="explicit remember intent",
                    note="The owner explicitly asked the assistant to remember this.",
                ),
                sentiment_score=sentiment_score,
                mood_tag=mood_tag,
            )
        else:
            # Backward-compatible path for a standalone handler in tests and
            # deployments that have not installed a shared memory backend.
            async with async_session_factory() as session:
                await session.execute(
                    text("""
                        INSERT INTO conversation_memory
                            (session_id, memory_type, memory_text, created_at,
                             sentiment_score, mood_tag)
                        VALUES (:sid, :mtype, :text, :now, :score, :mood)
                    """),
                    {
                        "sid": session_id,
                        "mtype": memory_type,
                        "text": content,
                        "now": datetime.now(UTC),
                        "score": sentiment_score,
                        "mood": mood_tag,
                    },
                )
                await session.commit()

        return HandlerResult(
            intent=Intent.STORE_MEMORY,
            context={
                "action": "stored",
                "content": content,
                "memory_type": memory_type,
                "sentiment_score": sentiment_score,
                "mood_tag": mood_tag,
            },
            memory_entries=[
                {
                    "action": "stored",
                    "type": memory_type,
                    "text": content,
                    "sentiment_score": sentiment_score,
                    "mood_tag": mood_tag,
                }
            ],
        )

    async def _recall(self, params: dict[str, Any]) -> HandlerResult:
        """Recall stored memories for a session."""
        session_id = params.get("session_id", "default")

        if self.memory_store is not None:
            question = (
                params.get("question") or params.get("content") or "recent memories"
            )
            rows = await self.memory_store.recall_hybrid(
                session_id=session_id, query_text=question, top_k=10
            )
            memories = [
                {
                    "text": row.get("memory_text") or row.get("content", ""),
                    "type": row.get("memory_type")
                    or row.get("category", "observation"),
                    "created": str(row.get("created_at") or ""),
                }
                for row in rows
            ]
        else:
            async with async_session_factory() as session:
                result = await session.execute(
                    text("""
                        SELECT memory_text, memory_type, created_at
                        FROM conversation_memory
                        WHERE session_id = :sid
                        ORDER BY created_at DESC
                        LIMIT 10
                    """),
                    {"sid": session_id},
                )
                memories = [
                    {"text": row[0], "type": row[1], "created": str(row[2])}
                    for row in result.fetchall()
                ]

        return HandlerResult(
            intent=Intent.RECALL_MEMORY,
            context={
                "action": "recalled",
                "memories": memories,
            },
            memory_entries=memories,
        )
