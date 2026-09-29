"""D-7's front door: the playlist read in, the preview (and the run's read-back) out.

The split mirrors D-5's: :mod:`spotify_ai.bulk_sync.ops` is the arithmetic,
:mod:`spotify_ai.bulk_sync.schemas` is the payload, and this module is the middle
— it reads one playlist's membership rows (:func:`playlist_sync_rows`), plans
every operation over them (:func:`spotify_ai.bulk_sync.ops.plan_all`), and renders
the :class:`~spotify_ai.bulk_sync.schemas.SyncPreview` the surface shows.

Two rules this module exists to keep:

* **the read is bounded and says so.**  A preview must state an *exact* number, so
  the read stops at :data:`spotify_ai.bulk_sync.ops.MAX_SYNC_ROWS` and, when it
  does, the plan's ``truncated`` flag turns the count into a labelled floor and
  the executor refuses it.  "We read 50,000 of them" is never rendered as
  "50,000".
* **a missing playlist is not an error and not an empty one.**  ``None`` from the
  read is :data:`~spotify_ai.bulk_sync.schemas.STATUS_MISSING_PLAYLIST`, which the
  page answers 404 to — the contract D-2's and D-5's pages already state.

Nothing here writes, and nothing here calls Spotify.
"""

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.bulk_sync import engine, ops, schemas
from spotify_ai.bulk_sync import scope as scope_module
from spotify_ai.db.queries import playlist_edit_source, playlist_sync_rows

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PlaylistSyncRead:
    """One playlist's membership rows, with the numbers that bound them."""

    playlist_id: int
    name: str
    spotify_id: str | None
    rows: tuple[ops.SyncRow, ...]
    rows_total: int
    truncated: bool


def _sync_row(row: dict[str, Any]) -> ops.SyncRow:
    """One query row as a :class:`~spotify_ai.bulk_sync.ops.SyncRow`."""
    return ops.SyncRow(
        playlist_track_id=int(row["playlist_track_id"]),
        position=int(row["position"]),
        track_id=row["track_id"],
        title=str(row["title"]),
        artist_id=row["artist_id"],
        artist_name=str(row["artist_name"]),
        track_uri=row["track_uri"],
        artist_uri=row["artist_uri"],
        artist_spotify_id=row["artist_spotify_id"],
        liked=bool(row["liked"]),
        followed=bool(row["followed"]),
    )


async def read_playlist(
    db: AsyncSession,
    playlist_id: int,
    *,
    limit: int = ops.MAX_SYNC_ROWS + 1,
) -> PlaylistSyncRead | None:
    """One playlist's rows, or ``None`` when the library holds no such playlist.

    One row over the playlist's whole membership list, up to *limit*: the preview
    needs every row to state an exact count, so the query is deliberately not
    paged — it is bounded once, and the bound is reported rather than hidden.
    """
    header = (await db.execute(playlist_edit_source(playlist_id))).mappings().first()
    if header is None:
        return None
    result = await db.execute(playlist_sync_rows(playlist_id, limit))
    raw = [dict(row) for row in result.mappings().all()]
    truncated = len(raw) > ops.MAX_SYNC_ROWS
    if truncated:
        raw = raw[: ops.MAX_SYNC_ROWS]
    return PlaylistSyncRead(
        playlist_id=playlist_id,
        name=str(header["name"] or f"playlist {playlist_id}"),
        spotify_id=(
            ops.spotify_playlist_id(raw[0].get("playlist_spotify_id")) if raw else None
        ),
        rows=tuple(_sync_row(row) for row in raw),
        rows_total=int(header["rows"]),
        truncated=truncated,
    )


def op_view(plan: ops.SyncPlan, report: Any = None) -> schemas.SyncOpPreview:
    """One plan rendered as the operation card a surface shows (D-7)."""
    view = scope_module.capability_view(report, plan.capability)
    listed = ops.sample(plan.items)
    return schemas.SyncOpPreview(
        op=plan.op,
        text=ops.OP_TEXT[plan.op],
        target=plan.target,
        owner=ops.OP_OWNER[plan.target],
        capability=plan.capability,
        capability_state=view.state,
        capability_measured=view.measured,
        capability_reason=view.reason,
        count=plan.count,
        rows_affected=plan.rows_affected,
        already=plan.already,
        batch_size=plan.batch_size,
        batches=plan.batches,
        exact=plan.exact,
        items=tuple(
            schemas.SyncItemView(
                kind=item.kind,
                key=item.key,
                label=item.label,
                detail=item.detail,
                occurrences=item.occurrences,
                positions=item.positions,
            )
            for item in listed
        ),
        items_truncated=len(listed) < plan.count,
        skipped=tuple(
            schemas.SkippedRowView(
                playlist_track_id=row.playlist_track_id,
                label=row.label,
                reason=row.reason,
            )
            for row in plan.skipped
        ),
        notes=plan.notes,
    )


def build_preview(read: PlaylistSyncRead, report: Any = None) -> schemas.SyncPreview:
    """Every operation's preview for one read playlist (D-7)."""
    plans = ops.plan_all(
        read.rows,
        playlist_id=read.playlist_id,
        playlist_name=read.name,
        playlist_spotify_id=read.spotify_id,
        rows_total=read.rows_total,
        truncated=read.truncated,
    )
    notes: list[str] = []
    if read.truncated:
        notes.append(
            "The playlist is longer than this read's ceiling, so every count "
            "below is a floor and no write will be offered until it is read whole."
        )
    return schemas.SyncPreview(
        status=schemas.STATUS_OK,
        playlist_id=read.playlist_id,
        playlist_name=read.name,
        playlist_spotify_id=read.spotify_id,
        rows_read=len(read.rows),
        rows_total=read.rows_total,
        truncated=read.truncated,
        exact=not read.truncated,
        ops=tuple(op_view(plan, report) for plan in plans),
        notes=tuple(notes),
    )


def missing_preview(playlist_id: int) -> schemas.SyncPreview:
    """The preview for a playlist the library does not hold (the page answers 404)."""
    return schemas.SyncPreview(
        status=schemas.STATUS_MISSING_PLAYLIST,
        playlist_id=playlist_id,
    )


async def preview_for(
    db: AsyncSession, playlist_id: int, report: Any = None
) -> schemas.SyncPreview:
    """Read *playlist_id* and preview every operation over it (D-7)."""
    read = await read_playlist(db, playlist_id)
    if read is None:
        return missing_preview(playlist_id)
    return build_preview(read, report)


def plan_for(read: PlaylistSyncRead, op: str) -> ops.SyncPlan:
    """One operation's plan over an already-read playlist — what a run executes."""
    return ops.plan(
        op,
        read.rows,
        playlist_id=read.playlist_id,
        playlist_name=read.name,
        playlist_spotify_id=read.spotify_id,
        rows_total=read.rows_total,
        truncated=read.truncated,
    )


def run_view(run: engine.SyncRun) -> schemas.SyncRunView:
    """One execution rendered as the read-back a surface shows (D-7)."""
    return schemas.SyncRunView(
        op=run.op,
        text=ops.OP_TEXT.get(run.op, run.op),
        dry_run=run.dry_run,
        status=run.status,
        planned=run.planned,
        applied=run.applied,
        batches=tuple(
            schemas.BatchView(
                index=batch.index,
                items=batch.items,
                status=batch.status,
                attempts=batch.attempts,
                audited=batch.audited,
                error=batch.error,
            )
            for batch in run.batches
        ),
        reason=run.reason,
        calls=tuple(call.describe() for call in run.calls),
    )
