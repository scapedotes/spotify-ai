"""24h DB-backed playlist Undo snapshots (Roadmap v6 P2.4).

Every natural-language playlist edit records the playlist's URI list *before*
the write.  Undo restores that list through the same batched Spotify write path
and marks the snapshot as spent, so a second Undo cannot revert a later edit.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import PlaylistUndoSnapshot

logger = logging.getLogger(__name__)

UNDO_TTL_HOURS = 24


def _public(row: PlaylistUndoSnapshot) -> dict[str, Any]:
    return {
        "id": row.id,
        "playlist_id": row.playlist_id,
        "playlist_name": row.playlist_name,
        "previous_uris": list(row.previous_uris or []),
        "new_uris": list(row.new_uris or []),
        "reason": row.reason,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "undone_at": row.undone_at.isoformat() if row.undone_at else None,
    }


async def record_snapshot(
    db: AsyncSession,
    *,
    playlist_id: str,
    previous_uris: list[str],
    new_uris: list[str],
    playlist_name: str = "",
    reason: str = "",
    ttl_hours: int = UNDO_TTL_HOURS,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Persist a pre-edit snapshot and return its public payload."""
    stamp = now or datetime.now(UTC)
    row = PlaylistUndoSnapshot(
        playlist_id=str(playlist_id)[:64],
        playlist_name=(playlist_name or "")[:200],
        previous_uris=[u for u in previous_uris if isinstance(u, str)],
        new_uris=[u for u in new_uris if isinstance(u, str)],
        reason=(reason or "")[:200],
        created_at=stamp,
        expires_at=stamp + timedelta(hours=max(1, ttl_hours)),
    )
    db.add(row)
    await db.flush()
    return _public(row)


async def latest_active_snapshot(
    db: AsyncSession,
    playlist_id: str,
    *,
    now: datetime | None = None,
) -> PlaylistUndoSnapshot | None:
    """Newest un-spent, un-expired snapshot for *playlist_id*."""
    stamp = now or datetime.now(UTC)
    stmt = (
        select(PlaylistUndoSnapshot)
        .where(
            PlaylistUndoSnapshot.playlist_id == str(playlist_id),
            PlaylistUndoSnapshot.undone_at.is_(None),
            PlaylistUndoSnapshot.expires_at > stamp,
        )
        .order_by(
            PlaylistUndoSnapshot.created_at.desc(), PlaylistUndoSnapshot.id.desc()
        )
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def active_snapshot_playlist_ids(
    db: AsyncSession,
    playlist_ids: list[str],
    *,
    now: datetime | None = None,
) -> set[str]:
    """Return the subset of *playlist_ids* that have an active 24h undo snapshot."""
    clean_ids = [str(pid) for pid in playlist_ids if pid]
    if not clean_ids:
        return set()
    stamp = now or datetime.now(UTC)
    stmt = select(PlaylistUndoSnapshot.playlist_id).where(
        PlaylistUndoSnapshot.playlist_id.in_(clean_ids),
        PlaylistUndoSnapshot.undone_at.is_(None),
        PlaylistUndoSnapshot.expires_at > stamp,
    )
    rows = (await db.execute(stmt)).scalars().all()
    return {str(pid) for pid in rows if pid}


async def mark_undone(
    db: AsyncSession, row: PlaylistUndoSnapshot, *, now: datetime | None = None
) -> None:
    row.undone_at = now or datetime.now(UTC)
    await db.flush()


async def list_snapshots(
    db: AsyncSession, playlist_id: str, *, limit: int = 10
) -> list[dict[str, Any]]:
    stmt = (
        select(PlaylistUndoSnapshot)
        .where(PlaylistUndoSnapshot.playlist_id == str(playlist_id))
        .order_by(
            PlaylistUndoSnapshot.created_at.desc(), PlaylistUndoSnapshot.id.desc()
        )
        .limit(max(1, min(limit, 50)))
    )
    rows = (await db.execute(stmt)).scalars().all()
    return [_public(row) for row in rows]


def snapshot_public(row: PlaylistUndoSnapshot) -> dict[str, Any]:
    return _public(row)
