"""Persistent suggested-prompt feedback (Roadmap v6 P3.1/P3.2).

Replaces the process-local ``_DISMISSED_SUGGESTIONS`` dict so dismissals survive
restarts and directly steer the next suggestion cycle.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import PromptFeedback
from spotify_ai.db.session import async_session_factory

logger = logging.getLogger(__name__)


async def record_feedback(
    *,
    session_key: str,
    action: str,
    label: str = "",
    query: str = "",
    kind: str | None = None,
    db: AsyncSession | None = None,
) -> bool:
    """Store one feedback event; return True when persisted."""
    row = PromptFeedback(
        session_key=(session_key or "default")[:160],
        action=(action or "")[:16],
        label=(label or "")[:200],
        query=(query or "")[:500],
        kind=(kind or None),
    )
    try:
        if db is not None:
            db.add(row)
            await db.flush()
            return True
        async with async_session_factory() as session:
            session.add(row)
            await session.commit()
        return True
    except Exception as exc:  # noqa: BLE001 — feedback must never break chat
        logger.debug("Prompt feedback persistence skipped: %s", exc)
        return False


async def dismissed_queries(
    session_key: str, *, db: AsyncSession | None = None, limit: int = 50
) -> set[str]:
    """Queries dismissed for this session key, newest first (bounded)."""
    stmt = (
        select(PromptFeedback.query)
        .where(
            PromptFeedback.session_key == (session_key or "default"),
            PromptFeedback.action == "dismiss",
            PromptFeedback.query != "",
        )
        .order_by(PromptFeedback.created_at.desc())
        .limit(max(1, min(limit, 200)))
    )
    try:
        if db is not None:
            rows = (await db.execute(stmt)).scalars().all()
        else:
            async with async_session_factory() as session:
                rows = (await session.execute(stmt)).scalars().all()
        return {str(q) for q in rows if q}
    except Exception as exc:  # noqa: BLE001
        logger.debug("Prompt dismissals read skipped: %s", exc)
        return set()


async def recent_feedback(
    *, db: AsyncSession | None = None, limit: int = 20
) -> list[dict[str, object]]:
    stmt = (
        select(PromptFeedback)
        .order_by(PromptFeedback.created_at.desc())
        .limit(max(1, min(limit, 100)))
    )
    try:
        if db is not None:
            rows = (await db.execute(stmt)).scalars().all()
        else:
            async with async_session_factory() as session:
                rows = (await session.execute(stmt)).scalars().all()
    except Exception:  # noqa: BLE001
        return []
    return [
        {
            "id": r.id,
            "session_key": r.session_key,
            "action": r.action,
            "label": r.label,
            "query": r.query,
            "kind": r.kind,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
