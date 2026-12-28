"""Active Hindsight learning directives, signal toggles & narrative (v6 P3.4)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import ConversationMemory, LearningDirective, SyncState

logger = logging.getLogger(__name__)

SIGNALS_SOURCE = "learning_signals"
DEFAULT_SIGNALS: dict[str, bool] = {
    "plays": True,
    "skips": True,
    "repeats": True,
    "likes": True,
    "prompt_feedback": True,
}


def _directive_public(row: LearningDirective) -> dict[str, Any]:
    return {
        "id": row.id,
        "directive": row.directive,
        "enabled": bool(row.enabled),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def list_directives(db: AsyncSession) -> list[dict[str, Any]]:
    rows = (
        (
            await db.execute(
                select(LearningDirective).order_by(
                    LearningDirective.created_at.asc(), LearningDirective.id.asc()
                )
            )
        )
        .scalars()
        .all()
    )
    return [_directive_public(r) for r in rows]


async def create_directive(
    db: AsyncSession, directive: str, *, enabled: bool = True
) -> dict[str, Any]:
    text_value = " ".join(str(directive or "").split())[:500]
    if not text_value:
        raise ValueError("directive is required")
    row = LearningDirective(directive=text_value, enabled=bool(enabled))
    db.add(row)
    await db.flush()
    return _directive_public(row)


async def update_directive(
    db: AsyncSession,
    directive_id: int,
    *,
    directive: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any] | None:
    values: dict[str, Any] = {"updated_at": datetime.now(UTC)}
    if directive is not None:
        cleaned = " ".join(str(directive).split())[:500]
        if not cleaned:
            raise ValueError("directive is required")
        values["directive"] = cleaned
    if enabled is not None:
        values["enabled"] = bool(enabled)
    result = await db.execute(
        update(LearningDirective)
        .where(LearningDirective.id == int(directive_id))
        .values(**values)
        .returning(LearningDirective)
    )
    row = result.scalar_one_or_none()
    return _directive_public(row) if row is not None else None


async def delete_directive(db: AsyncSession, directive_id: int) -> bool:
    result = await db.execute(
        delete(LearningDirective).where(LearningDirective.id == int(directive_id))
    )
    return bool(result.rowcount)


async def get_signal_settings(db: AsyncSession) -> dict[str, bool]:
    row = (
        await db.execute(
            select(SyncState.details).where(SyncState.source == SIGNALS_SOURCE)
        )
    ).scalar_one_or_none()
    out = dict(DEFAULT_SIGNALS)
    if isinstance(row, dict):
        for key in out:
            if key in row:
                out[key] = bool(row[key])
    return out


async def set_signal_settings(
    db: AsyncSession, values: dict[str, Any]
) -> dict[str, bool]:
    current = await get_signal_settings(db)
    for key in current:
        if key in values:
            current[key] = bool(values[key])
    stmt = pg_insert(SyncState).values(source=SIGNALS_SOURCE, details=current)
    stmt = stmt.on_conflict_do_update(
        index_elements=[SyncState.source], set_={"details": stmt.excluded.details}
    )
    await db.execute(stmt)
    return current


async def learning_narrative(db: AsyncSession, *, limit: int = 8) -> dict[str, Any]:
    """Recent learned memories + honest provenance label for /insights."""
    rows = (
        (
            await db.execute(
                select(ConversationMemory)
                .where(ConversationMemory.retired_at.is_(None))
                .order_by(
                    ConversationMemory.pinned_at.desc().nullslast(),
                    ConversationMemory.created_at.desc(),
                )
                .limit(max(1, min(limit, 25)))
            )
        )
        .scalars()
        .all()
    )
    total = int(
        (
            await db.execute(
                select(ConversationMemory.id).where(
                    ConversationMemory.retired_at.is_(None)
                )
            )
        )
        .scalars()
        .all()
        .__len__()
    )
    # Honest provenance: Hindsight is only claimed when it is configured.
    import os

    hindsight_configured = bool(
        os.getenv("HINDSIGHT_API_URL") or os.getenv("HINDSIGHT_MCP_URL")
    )
    provenance = "Hindsight" if hindsight_configured else "Local Memory (pgvector)"
    items = [
        {
            "id": r.id,
            "text": str(r.memory_text or "")[:240],
            "type": str(r.memory_type or "observation"),
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "pinned": r.pinned_at is not None,
            "provenance": provenance,
        }
        for r in rows
    ]
    return {
        "total": total,
        "items": items,
        "provenance": provenance,
        "narrative": (
            f"SpotRecap has learned {total} durable memory item(s) from your listening, "
            f"likes, skips and prompt feedback."
            if total
            else "SpotRecap has not learned any durable memory yet — play, like or refine a playlist to begin."
        ),
    }
