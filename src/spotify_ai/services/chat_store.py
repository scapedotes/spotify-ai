"""Durable chat history for the assistant.

``ConversationManager`` keeps the last turns in memory for prompt context; this
store is the durable side — one ``chat_sessions`` row per session and one
``chat_messages`` row per turn, with the routing metadata (intent, provider,
model, latency) that produced each answer.  The web UI lists sessions and replays
turns from here, so history survives a restart and can be analysed later (which
questions actually get asked, which rail answered them).
"""

import logging
from datetime import UTC, datetime
from typing import Any, Optional

from sqlalchemy import delete, func, select

from spotify_ai.db.models import ChatMessage, ChatSession
from spotify_ai.db.session import async_session_factory

logger = logging.getLogger(__name__)

TITLE_MAX_CHARS = 80


class ChatStore:
    """Persist and read chat sessions and turns."""

    @classmethod
    async def ensure_session(
        cls,
        session_id: str,
        title: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> None:
        """Create the session row when it does not exist yet."""
        async with async_session_factory() as db:
            existing = await db.get(ChatSession, session_id)
            if existing is not None:
                return
            db.add(
                ChatSession(
                    session_id=session_id,
                    title=title,
                    metadata_=metadata or {},
                )
            )
            await db.commit()

    @classmethod
    async def append_turn(
        cls,
        session_id: str,
        question: str,
        answer: str,
        intent: Optional[str] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        latency_ms: Optional[int] = None,
        tool_calls: Optional[list] = None,
        sources: Optional[list] = None,
        metadata: Optional[dict] = None,
    ) -> None:
        """Persist a question/answer pair and bump the session counters."""
        title = (question or "").strip()[:TITLE_MAX_CHARS] or None
        async with async_session_factory() as db:
            session = await db.get(ChatSession, session_id)
            if session is None:
                session = ChatSession(
                    session_id=session_id, title=title, metadata_=metadata or {}
                )
                db.add(session)
            elif session.title is None and title:
                session.title = title

            db.add(
                ChatMessage(
                    session_id=session_id,
                    role="user",
                    content=question or "",
                    intent=intent,
                )
            )
            db.add(
                ChatMessage(
                    session_id=session_id,
                    role="assistant",
                    content=answer or "",
                    intent=intent,
                    provider=provider,
                    model=model,
                    latency_ms=latency_ms,
                    tool_calls=tool_calls or [],
                    sources=sources or [],
                )
            )
            session.turn_count = (session.turn_count or 0) + 1
            session.last_intent = intent
            session.updated_at = datetime.now(UTC)
            await db.commit()

    @classmethod
    async def history(cls, session_id: str, limit: int = 100) -> list[dict[str, Any]]:
        """Return the most recent turns of a session, oldest first."""
        async with async_session_factory() as db:
            rows = (
                (
                    await db.execute(
                        select(ChatMessage)
                        .where(ChatMessage.session_id == session_id)
                        .order_by(ChatMessage.id.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
        return [
            {
                "id": row.id,
                "role": row.role,
                "content": row.content,
                "intent": row.intent,
                "provider": row.provider,
                "model": row.model,
                "latency_ms": row.latency_ms,
                "tool_calls": row.tool_calls,
                "sources": row.sources,
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in reversed(rows)
        ]

    @classmethod
    async def list_sessions(
        cls, limit: int = 50, include_archived: bool = False
    ) -> list[dict[str, Any]]:
        """List sessions newest first, with their turn counts."""
        async with async_session_factory() as db:
            stmt = (
                select(ChatSession).order_by(ChatSession.updated_at.desc()).limit(limit)
            )
            if not include_archived:
                stmt = stmt.where(ChatSession.archived.is_(False))
            rows = (await db.execute(stmt)).scalars().all()
        return [
            {
                "session_id": row.session_id,
                "title": row.title,
                "turn_count": row.turn_count,
                "last_intent": row.last_intent,
                "started_at": row.started_at.isoformat() if row.started_at else None,
                "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            }
            for row in rows
        ]

    @classmethod
    async def archive(cls, session_id: str, archived: bool = True) -> bool:
        """Mark a session archived (or bring it back)."""
        async with async_session_factory() as db:
            session = await db.get(ChatSession, session_id)
            if session is None:
                return False
            session.archived = archived
            await db.commit()
            return True

    @classmethod
    async def delete(cls, session_id: str) -> bool:
        """Delete a session and its turns."""
        async with async_session_factory() as db:
            result = await db.execute(
                delete(ChatSession).where(ChatSession.session_id == session_id)
            )
            await db.commit()
            return bool(getattr(result, "rowcount", 0))

    @classmethod
    async def stats(cls) -> dict[str, Any]:
        """Return total sessions, turns and the intents asked most often."""
        async with async_session_factory() as db:
            sessions = (
                await db.execute(select(func.count(ChatSession.session_id)))
            ).scalar() or 0
            messages = (
                await db.execute(select(func.count(ChatMessage.id)))
            ).scalar() or 0
            intents = await db.execute(
                select(ChatMessage.intent, func.count(ChatMessage.id))
                .where(ChatMessage.intent.is_not(None))
                .group_by(ChatMessage.intent)
                .order_by(func.count(ChatMessage.id).desc())
                .limit(10)
            )
        return {
            "sessions": int(sessions),
            "messages": int(messages),
            "top_intents": {intent: int(count) for intent, count in intents.all()},
        }
