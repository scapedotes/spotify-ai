"""Conversation history manager for the AI chat system with PostgreSQL persistence.

Provides an in-memory session cache that maintains a list of (question, answer)
turns per session, backed by PostgreSQL `chat_sessions` and `chat_messages` tables.
Gracefully degrades to purely in-memory storage if PostgreSQL is offline or unreachable.
"""

from collections import defaultdict
import logging
from typing import Any, Callable, Optional

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, OperationalError

from spotify_ai.db.models import ChatMessage

logger = logging.getLogger(__name__)


class ConversationManager:
    """Conversation history per session with PostgreSQL persistence and in-memory fallback.

    Each session stores a chronological list of message dicts compatible with
    the Anthropic Messages API format:

        {"role": "user", "content": "..."}
        {"role": "assistant", "content": "..."}

    Usage (synchronous / in-memory):

        manager = ConversationManager()
        manager.add_turn("session-1", "What is my top artist?", "Your top artist is ...")
        context = manager.get_context("session-1", n_last=5)

    Usage (async / persistent with DB fallback):

        manager = ConversationManager()
        await manager.add_turn_async("session-1", "What is my top artist?", "Your top artist is ...")
        context = await manager.get_context_async("session-1", n_last=5)
    """

    def __init__(
        self,
        session_factory: Optional[Callable[[], Any]] = None,
        enable_persistence: bool = True,
    ) -> None:
        self._sessions: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._session_factory = session_factory
        self._enable_persistence = enable_persistence

    def _get_session_factory(self) -> Callable[[], Any]:
        """Lazy load async_session_factory from spotify_ai.db.session."""
        if self._session_factory is not None:
            return self._session_factory
        from spotify_ai.db.session import async_session_factory

        return async_session_factory

    # -----------------------------------------------------------------------
    # Synchronous API (preserves full backwards compatibility)
    # -----------------------------------------------------------------------

    def get_context(
        self,
        session_id: str,
        n_last: int = 10,
    ) -> list[dict[str, Any]]:
        """Return the last *n_last* turns for a session from in-memory cache."""
        history = self._sessions.get(session_id, [])
        if n_last <= 0:
            return list(history)
        return history[-n_last * 2 :]  # each turn = 2 messages

    def get_compacted_context(
        self,
        session_id: str,
        *,
        keep_recent_turns: int = 8,
        max_chars: int = 24000,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Return a token-safe sliding context window with automatic rolling summary.

        When a conversation exceeds *keep_recent_turns* or *max_chars*, older turns
        are compressed into a concise rolling-summary pair at the head of the window
        so 20+ turn threads never crash on token limits while preserving key entities.
        """
        history = list(self._sessions.get(session_id, []))
        total_msgs = len(history)
        total_turns = total_msgs // 2
        keep_msgs = max(2, keep_recent_turns * 2)

        compacted = False
        result: list[dict[str, Any]] = history
        if total_msgs > keep_msgs:
            older = history[:-keep_msgs]
            recent = history[-keep_msgs:]
            summary_lines: list[str] = []
            for i in range(0, len(older), 2):
                q = str(older[i].get("content", "")).strip().replace("\n", " ")[:120]
                a = (
                    str(older[i + 1].get("content", "")).strip().replace("\n", " ")[:140]
                    if i + 1 < len(older)
                    else ""
                )
                summary_lines.append(f"- User asked: {q} | Assistant: {a}")
            summary_text = (
                f"[Rolling summary of {len(older) // 2} earlier turns]\n"
                + "\n".join(summary_lines[-14:])
            )
            if len(summary_text) > 3600:
                summary_text = summary_text[:3580] + "…"
            result = [
                {"role": "user", "content": summary_text},
                {
                    "role": "assistant",
                    "content": "Understood — I have the context from our earlier turns.",
                },
                *recent,
            ]
            compacted = True

        # Enforce hard character budget (~4 chars/token)
        while len(result) > 4 and sum(len(str(m.get("content", ""))) for m in result) > max_chars:
            # Drop oldest non-summary turn pair
            drop_idx = 2 if compacted and len(result) > 6 else 0
            del result[drop_idx : drop_idx + 2]
            compacted = True

        total_chars = sum(len(str(m.get("content", ""))) for m in result)
        est_tokens = max(1, total_chars // 4) if total_chars else 0
        max_tokens = max(1024, max_chars // 4)
        usage = {
            "turns": total_turns,
            "window_messages": len(result),
            "estimated_tokens": est_tokens,
            "max_tokens": max_tokens,
            "pct": min(100, round((est_tokens / max_tokens) * 100)),
            "compacted": compacted,
        }
        return result, usage

    def context_usage(self, session_id: str, max_chars: int = 24000) -> dict[str, Any]:
        """Return lightweight context-window usage stats for UI telemetry."""
        _, usage = self.get_compacted_context(session_id, max_chars=max_chars)
        return usage

    def add_turn(self, session_id: str, question: str, answer: str) -> None:
        """Record a user question and the assistant answer in memory."""
        self._sessions[session_id].append({"role": "user", "content": question})
        self._sessions[session_id].append({"role": "assistant", "content": answer})

    def get_history(
        self,
        session_id: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Return conversation history as ordered list of turn summaries from memory."""
        history = self._sessions.get(session_id, [])
        pairs: list[dict[str, Any]] = []
        for i in range(0, len(history), 2):
            if i + 1 >= len(history):
                break
            pairs.append(
                {
                    "question": history[i].get("content", ""),
                    "answer": history[i + 1].get("content", ""),
                    "turn": len(pairs) + 1,
                }
            )
            if len(pairs) >= limit:
                break
        return pairs

    def clear(self, session_id: str) -> None:
        """Remove in-memory history for a session."""
        self._sessions.pop(session_id, None)

    @property
    def active_sessions(self) -> list[str]:
        """Return a list of session IDs that have stored in-memory history."""
        return list(self._sessions.keys())

    # -----------------------------------------------------------------------
    # Asynchronous Persistent API (PostgreSQL backed with graceful fallback)
    # -----------------------------------------------------------------------

    async def get_context_async(
        self,
        session_id: str,
        n_last: int = 10,
    ) -> list[dict[str, Any]]:
        """Return context turns, querying PostgreSQL if not cached in memory.

        If the database is unavailable, logs a warning and returns from in-memory.
        """
        # If already cached in memory, return immediately
        if session_id in self._sessions and self._sessions[session_id]:
            return self.get_context(session_id, n_last=n_last)

        if not self._enable_persistence:
            return self.get_context(session_id, n_last=n_last)

        # Attempt to load recent messages from PostgreSQL
        try:
            factory = self._get_session_factory()
            async with factory() as db:
                limit = (n_last * 2) if n_last > 0 else 50
                stmt = (
                    select(ChatMessage)
                    .where(ChatMessage.session_id == session_id)
                    .order_by(ChatMessage.id.desc())
                    .limit(limit)
                )
                result = await db.execute(stmt)
                rows = list(result.scalars().all())
                if rows:
                    # Rows are newest first; reverse for chronological order
                    cached = [
                        {"role": r.role, "content": r.content} for r in reversed(rows)
                    ]
                    self._sessions[session_id] = cached
                    return self.get_context(session_id, n_last=n_last)
        except (OperationalError, DBAPIError, Exception) as exc:
            logger.warning(
                "Database unavailable for chat context retrieval for session %s (%s); "
                "degrading to in-memory store",
                session_id,
                exc,
            )

        return self.get_context(session_id, n_last=n_last)

    async def add_turn_async(
        self,
        session_id: str,
        question: str,
        answer: str,
        intent: Optional[str] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        tool_calls: Optional[list] = None,
        sources: Optional[list] = None,
    ) -> None:
        """Record turn in in-memory cache and persist to PostgreSQL.

        If PostgreSQL is offline or unreachable, degradation is automatic and
        the exception is caught and logged.
        """
        # Always update memory first (zero latency, zero-risk fallback)
        self.add_turn(session_id, question, answer)

        if not self._enable_persistence:
            return

        try:
            from spotify_ai.services.chat_store import ChatStore

            await ChatStore.ensure_session(session_id)
            await ChatStore.append_turn(
                session_id,
                question,
                answer,
                intent=intent,
                provider=provider,
                model=model,
                tool_calls=tool_calls or [],
                sources=sources or [],
            )
        except (OperationalError, DBAPIError, Exception) as exc:
            logger.warning(
                "Database unavailable for chat turn persistence for session %s (%s); "
                "degraded to in-memory store",
                session_id,
                exc,
            )

    async def get_history_async(
        self,
        session_id: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Return turn history from PostgreSQL, falling back to in-memory on error."""
        if self._enable_persistence:
            try:
                from spotify_ai.services.chat_store import ChatStore

                stored = await ChatStore.history(session_id, limit=limit)
                if stored:
                    return stored
            except (OperationalError, DBAPIError, Exception) as exc:
                logger.warning(
                    "Database unavailable for chat history retrieval for %s (%s); "
                    "falling back to in-memory",
                    session_id,
                    exc,
                )

        return self.get_history(session_id, limit=limit)

    async def clear_async(self, session_id: str) -> None:
        """Clear session in-memory and in PostgreSQL if available."""
        self.clear(session_id)
        if self._enable_persistence:
            try:
                from spotify_ai.services.chat_store import ChatStore

                await ChatStore.delete(session_id)
            except Exception as exc:
                logger.warning(
                    "Failed to delete chat session %s in DB: %s", session_id, exc
                )
