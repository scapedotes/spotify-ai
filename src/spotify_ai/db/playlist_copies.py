"""An in-app copy, and the provenance link that makes it one (D-8).

Roadmap acceptance (verbatim): *"A copy in-app is a new row set with a provenance
link to its source"*.

This module is the **second** step of the copy, and it only ever runs after the
first: :func:`spotify_ai.playlist_studio.transfer.copy_preview` reads the source,
states the exact row count and the name the copy would take, and writes nothing
(Phase D's preview-first rule).  What is here is what a *confirmed* preview does:

* :func:`copy_source` — the read the preview is built from (the source's name,
  its own row count, and its rows in order);
* :func:`create_copy` — the write: a new ``user_playlists`` row, one
  ``playlist_tracks`` row per copied row (renumbered ``1..n``), and the
  ``studio.playlist_copies`` row that says where it all came from.

**The provenance row is not optional and not a separate transaction.**  All three
inserts go through the caller's :class:`AsyncSession` and one ``flush``, so the
request that owns the session commits them together or not at all.  A copy whose
link failed to write would be exactly the look-alike the acceptance excludes, and
:func:`has_provenance` is how a test — or a future audit — asks the question
directly instead of inferring it from a name.

**A row whose track is gone is copied too.**  ``playlist_tracks.track_id`` is
``ON DELETE SET NULL``, and such a row is still one of the playlist's rows, so the
copy carries it (with a ``NULL`` track) rather than quietly shortening the new
playlist.  The alternative — dropping it — would make the copy's length disagree
with the source's, which is the one thing a copy may not do.

Nothing here commits, sends or calls out: the session's owner does that, exactly
as :mod:`spotify_ai.db.playlist_covers` leaves it.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import COPY_OPS, PlaylistCopy, PlaylistTrack, UserPlaylist
from spotify_ai.db.queries import playlist_edit_source, playlist_export_rows
from spotify_ai.playlist_studio.exports import ExportRow, renumber
from spotify_ai.playlist_studio.transfer import COPY_OP

logger = logging.getLogger(__name__)

#: How many of a playlist's rows one read may return.  The same ceiling D-5's
#: preview uses, for the same reason: a copy of a list longer than this would be
#: a copy of rows the caller never saw.
COPY_READ_LIMIT_DEFAULT = 5000
COPY_READ_LIMIT_MAX = 20000


class CopySourceMissing(LookupError):
    """There is no playlist with that id — the 404 of every copy route."""


@dataclass(frozen=True, slots=True)
class CopySource:
    """One playlist as a copy sees it: its name, its length, and its rows."""

    playlist_id: int
    name: str
    rows_total: int
    rows: tuple[ExportRow, ...]

    @property
    def rows_read(self) -> int:
        """How many rows the read returned — ``< rows_total`` means truncated."""
        return len(self.rows)

    @property
    def truncated(self) -> bool:
        """Whether the read stopped short of the playlist's own length."""
        return self.rows_read < self.rows_total


@dataclass(frozen=True, slots=True)
class CopyProvenance:
    """The stored link from a copy back to what it was copied from."""

    copy_playlist_id: int
    source_playlist_id: int | None
    op: str
    copied_rows: int
    created_at: datetime | None


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def _export_row(record: Any) -> ExportRow:
    """One query row as an :class:`ExportRow`.

    ``spotify_uri`` comes back as ``None`` for a membership whose track is gone
    (the LEFT join), which is an empty location rather than a missing row.
    """
    mapping = record._mapping
    return ExportRow(
        position=int(mapping["position"]),
        artist=str(mapping["artist"]),
        title=str(mapping["title"]),
        duration_ms=(
            None if mapping["duration_ms"] is None else int(mapping["duration_ms"])
        ),
        spotify_uri=str(mapping["spotify_uri"] or ""),
        track_id=None if mapping["track_id"] is None else int(mapping["track_id"]),
    )


async def playlist_name(session: AsyncSession, playlist_id: int) -> str | None:
    """One playlist's name, or ``None`` when there is no such playlist.

    ``None`` is the 404 in every copy and export route, and only that — an empty
    playlist is a playlist, and its copy is an empty copy.
    """
    found = await session.execute(
        select(UserPlaylist.name).where(UserPlaylist.id == playlist_id)
    )
    return found.scalar_one_or_none()


async def copy_source(
    session: AsyncSession,
    playlist_id: int,
    limit: int = COPY_READ_LIMIT_DEFAULT,
) -> CopySource:
    """One playlist's name, its own row count and its rows, or raise.

    The count comes from :func:`spotify_ai.db.queries.playlist_edit_source`, which
    counts ``playlist_tracks`` — the membership rows a copy is made of — rather
    than the rows that resolve to a track.  The two are the same today (0 of the
    636,243 membership rows carry a ``NULL`` ``track_id``, measured 2026-09-28)
    and would differ the day one did; the copy follows the membership rows either
    way, because they are what the playlist *is*.
    """
    header = (await session.execute(playlist_edit_source(playlist_id))).first()
    if header is None:
        raise CopySourceMissing(f"no playlist with id {playlist_id}")
    size = max(1, min(int(limit), COPY_READ_LIMIT_MAX))
    records = (await session.execute(playlist_export_rows(playlist_id, size))).all()
    name = str(header._mapping["name"] or f"playlist {playlist_id}")
    return CopySource(
        playlist_id=int(playlist_id),
        name=name,
        rows_total=int(header._mapping["rows"]),
        rows=tuple(_export_row(record) for record in records),
    )


async def existing_names(session: AsyncSession) -> list[str]:
    """Every playlist name in the library, for :func:`copy_name` to avoid.

    One column read, and deliberately not a filter: a copy's name has to be free
    against *all* of them, not just against a prefix a query guessed at.
    """
    found = await session.execute(select(UserPlaylist.name))
    return [str(name) for (name,) in found.all()]


async def copy_provenance(
    session: AsyncSession, copy_playlist_id: int
) -> CopyProvenance | None:
    """The stored provenance of a copy, or ``None`` when there is none."""
    row = (
        await session.execute(
            select(PlaylistCopy).where(
                PlaylistCopy.copy_playlist_id == copy_playlist_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    return CopyProvenance(
        copy_playlist_id=int(row.copy_playlist_id),
        source_playlist_id=(
            None if row.source_playlist_id is None else int(row.source_playlist_id)
        ),
        op=str(row.op),
        copied_rows=int(row.copied_rows),
        created_at=row.created_at,
    )


async def has_provenance(session: AsyncSession, copy_playlist_id: int) -> bool:
    """Whether a playlist carries a provenance link — the acceptance, asked.

    A copy with no link is not a copy, so this is the predicate a test asserts
    and a surface could refuse to call a copy.
    """
    return await copy_provenance(session, copy_playlist_id) is not None


async def copies_of(session: AsyncSession, source_playlist_id: int) -> tuple[int, ...]:
    """The playlists that were copied from *source_playlist_id*, oldest first."""
    found = await session.execute(
        select(PlaylistCopy.copy_playlist_id)
        .where(PlaylistCopy.source_playlist_id == source_playlist_id)
        .order_by(PlaylistCopy.copy_playlist_id.asc())
    )
    return tuple(int(row) for (row,) in found.all())


# ---------------------------------------------------------------------------
# The write
# ---------------------------------------------------------------------------


async def create_copy(
    session: AsyncSession,
    *,
    source_playlist_id: int | None,
    name: str,
    rows: Sequence[ExportRow],
    op: str = COPY_OP,
) -> int:
    """Write the copy: a new playlist, its rows, and its provenance link.

    Returns the new playlist's id.  The three inserts share the caller's session
    and one ``flush``, so they are one transaction: the provenance row cannot be
    left behind by a failure that kept the playlist, and the playlist cannot
    exist without it.

    ``rows`` are renumbered ``1..n`` by
    :func:`spotify_ai.playlist_studio.exports.renumber`, because a copy is a new
    row set and its positions are its own — the source's may be sparse or shared.
    ``total_duration_ms`` sums what is measured and ignores what is not, so an
    unmeasured row does not read as a zero-length one.
    """
    if op not in COPY_OPS:
        raise ValueError(
            f"unknown copy operation {op!r}; expected one of {', '.join(COPY_OPS)}"
        )
    if source_playlist_id is not None and not await _playlist_exists(
        session, source_playlist_id
    ):
        raise CopySourceMissing(f"no playlist with id {source_playlist_id}")

    copied = renumber(rows)
    duration = sum(row.duration_ms or 0 for row in copied)
    playlist = UserPlaylist(
        name=name,
        description=(
            f"Copied from playlist {source_playlist_id}"
            if source_playlist_id is not None
            else "Copied in the playlist studio"
        ),
        track_count=len(copied),
        total_duration_ms=duration,
    )
    session.add(playlist)
    await session.flush()
    copy_id = int(playlist.id)

    for row in copied:
        session.add(
            PlaylistTrack(
                playlist_id=copy_id,
                track_id=row.track_id,
                position=row.position,
            )
        )
    session.add(
        PlaylistCopy(
            copy_playlist_id=copy_id,
            source_playlist_id=source_playlist_id,
            op=op,
            copied_rows=len(copied),
        )
    )
    await session.flush()
    logger.info(
        "playlist copy: %s -> %s (%s rows, op=%s)",
        source_playlist_id,
        copy_id,
        len(copied),
        op,
    )
    return copy_id


async def copied_row_count(session: AsyncSession, playlist_id: int) -> int:
    """How many membership rows a playlist holds — the copy's own length."""
    found = await session.execute(
        select(func.count())
        .select_from(PlaylistTrack)
        .where(PlaylistTrack.playlist_id == playlist_id)
    )
    return int(found.scalar_one())


async def _playlist_exists(session: AsyncSession, playlist_id: int) -> bool:
    """Whether ``user_playlists`` carries this id (a key-only read)."""
    found = await session.execute(
        select(UserPlaylist.id).where(UserPlaylist.id == playlist_id)
    )
    return found.scalar_one_or_none() is not None
