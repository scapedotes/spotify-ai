"""Handler for storing and recalling user memories."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from spotify_ai.ai.client import LLMClient
from spotify_ai.ai.handlers import HandlerBase, HandlerResult, Intent
from spotify_ai.ai.memory.scorer import score_memory_text
from spotify_ai.db.session import async_session_factory


class MemoryHandler(HandlerBase):
    """Handle store_memory and recall_memory intents.

    Writes to and reads from the ``conversation_memory`` table.
    The ``_intent`` parameter in ``params`` tells the handler which
    action to take.
    """

    def __init__(self, llm: LLMClient) -> None:
        super().__init__(llm)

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
