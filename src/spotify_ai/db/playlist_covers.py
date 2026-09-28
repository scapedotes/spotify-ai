"""A playlist's chosen cover — the candidate artwork, and the uploaded one (D-10).

Roadmap acceptance (verbatim): *"A cover can be chosen from candidate artwork
already in the DB; the deferral is recorded in the anti-scope section with its
reason"*.

**What "candidate artwork already in the DB" honestly is.**  This database holds
no image bytes and no artwork URL anywhere: ``albums`` is
``id · spotify_uri · name`` and ``user_playlists`` has no cover column — the same
measurement against ``information_schema`` that :mod:`spotify_ai.web.covers`
records for D-1.  So the candidates are what *is* already here — the rows of the
albums this playlist's own tracks belong to — and each candidate is painted by
the app deterministically (:func:`spotify_ai.web.covers.album_cover_svg`), the
same discipline D-1's playlist covers follow.  What D-10 stores is **which album
the cover comes from**; a real Spotify image URL would arrive as a third source
later without changing this module's shape.

**Uploads store real bytes.**  ``covers.playlist_covers.image_data`` holds them,
and the type is *sniffed from the bytes* — never taken from the client's
``Content-Type``, which is why :func:`sniff_image_mime` exists rather than a
trusted header.  SVG is refused deliberately: covers are served from this app's
own origin, so an SVG carrying a ``<script>`` would be a hole the app opened
itself.  ``UPLOAD_MAX_BYTES`` keeps one accidental full-resolution photo (a
modern phone shot is 3–8 MB) out of a row, and the limit is stated to the user
rather than silently truncating.

**The AI variant is deferred, not stubbed.**  ``ROADMAP.md`` § Anti-scope records
it: *"AI-generated playlist covers (``IMG-9``) — a paid image model for a
cosmetic result."*  Nothing in this module generates or calls out for an image,
and no code path is half-written behind a flag: there is nothing to switch on.

**Writes are upserts on one row.**  ``playlist_id`` is the primary key, so a new
choice replaces the old one; "use the generated cover" deletes the row, which is
exactly what "no row means the generated cover" means in the schema.  Every
function here takes the caller's :class:`AsyncSession` and flushes — committing
is the request's business (``spotify_ai.db.session.get_db``), so a failed route
rolls back with it.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import (
    COVER_SOURCE_ALBUM,
    COVER_SOURCE_UPLOAD,
    Album,
    PlaylistCover,
    PlaylistTrack,
    Track,
    UserPlaylist,
)

log = logging.getLogger(__name__)

__all__ = [
    "COVER_CANDIDATES_LIMIT_DEFAULT",
    "COVER_CANDIDATES_LIMIT_MAX",
    "COVER_SOURCE_ALBUM",
    "COVER_SOURCE_UPLOAD",
    "COVER_SOURCES",
    "UPLOAD_MAX_BYTES",
    "UPLOAD_MIME_TYPES",
    "CoverCandidate",
    "CoverChoice",
    "clear_cover",
    "cover_candidates",
    "cover_choice",
    "cover_image_bytes",
    "is_candidate",
    "playlist_exists",
    "set_album_cover",
    "set_upload_cover",
    "sniff_image_mime",
    "upload_rejection",
]

#: The two shapes a stored choice can have.  There is deliberately no
#: ``generated`` value: the generated cover *is* the absence of a row.
COVER_SOURCES: tuple[str, ...] = (COVER_SOURCE_ALBUM, COVER_SOURCE_UPLOAD)

#: How many album candidates one picker offers, and the ceiling a caller may
#: ask for.  A 400-track playlist can span more than a hundred albums; the
#: ceiling is a browsing limit, not a statement about the playlist — the picker
#: says how many it is showing and how many the playlist has.
COVER_CANDIDATES_LIMIT_DEFAULT = 24
COVER_CANDIDATES_LIMIT_MAX = 96

#: The largest image a cover may be.  2 MB fits a 1500×1500 JPEG comfortably
#: (Spotify's own artwork is 640×640) and keeps a stray DSLR photo out.
UPLOAD_MAX_BYTES = 2 * 1024 * 1024

#: What an upload may be, by magic bytes.  Raster only, on purpose: SVG is a
#: document that can carry script, and a cover is served from our own origin.
#: Keys are the values stored in ``image_mime``.
UPLOAD_MIME_TYPES: tuple[str, ...] = (
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
)


@dataclass(frozen=True)
class CoverCandidate:
    """One album the playlist already holds — a cover it may borrow.

    ``tracks`` is how many of the playlist's membership rows are this album's,
    so the picker can offer the album the playlist leans on most first.
    """

    album_id: int
    album_name: str
    tracks: int


@dataclass(frozen=True)
class CoverChoice:
    """A stored cover choice, resolved enough to render and to report.

    ``album_name`` is ``None`` when the choice named an album the catalogue no
    longer has (``albums.id`` was nulled out from under it): the caller then
    falls back to the generated cover and can say so, rather than drawing a
    blank card.
    """

    source: str
    album_id: int | None
    album_name: str | None
    image_mime: str | None
    image_bytes: int | None
    updated_at: datetime | None


# ---------------------------------------------------------------------------
# What an upload may be — the bytes decide, not the client
# ---------------------------------------------------------------------------


def sniff_image_mime(data: bytes) -> str | None:
    """The image type *data* actually is, or ``None`` when it is not an image.

    Magic bytes only, and only for the four raster types in
    :data:`UPLOAD_MIME_TYPES`.  The client's ``Content-Type`` is not consulted
    anywhere in this module: a file's name and its declared type are both the
    uploader's claim, and this response is served back from our own origin.
    """
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def upload_rejection(data: bytes) -> str | None:
    """Why *data* cannot be a cover, as a code, or ``None`` when it can.

    A code rather than a sentence on purpose: the wording is the page's business
    (``spotify_ai.web.pages._COVER_ERRORS``) and a code can be asserted on.  The
    three refusals are the three ways an upload fails — nothing selected, too
    big, not one of the four types.
    """
    if not data:
        return "empty-upload"
    if len(data) > UPLOAD_MAX_BYTES:
        return "too-large"
    if sniff_image_mime(data) is None:
        return "not-an-image"
    return None


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


async def playlist_exists(session: AsyncSession, playlist_id: int) -> bool:
    """Whether ``user_playlists`` carries this id.

    A key-only read, so the cover page can answer 404 for a playlist that is not
    there without loading the playlist.
    """
    found = await session.execute(
        select(UserPlaylist.id).where(UserPlaylist.id == playlist_id)
    )
    return found.scalar_one_or_none() is not None


async def playlist_name(session: AsyncSession, playlist_id: int) -> str | None:
    """One playlist's name, or ``None`` when there is no such playlist.

    ``None`` is the 404 in both cover routes, and the name is what the generated
    cover spells — the same point lookup D-1's grid cover does.
    """
    found = await session.execute(
        select(UserPlaylist.name).where(UserPlaylist.id == playlist_id)
    )
    return found.scalar_one_or_none()


async def cover_candidates(
    session: AsyncSession,
    playlist_id: int,
    limit: int = COVER_CANDIDATES_LIMIT_DEFAULT,
) -> list[CoverCandidate]:
    """The albums this playlist already holds, most-represented first.

    One statement: ``playlist_tracks`` ⋈ ``tracks`` ⋈ ``albums``, grouped by
    album, ordered by how many of the playlist's rows each album accounts for,
    then by name for a stable order across equal counts.  A membership row whose
    track is gone (or whose track has no album) simply contributes nothing —
    there is no artwork behind it to offer.
    """
    size = max(1, min(int(limit), COVER_CANDIDATES_LIMIT_MAX))
    hits = func.count().label("tracks")
    stmt = (
        select(Album.id, Album.name, hits)
        .join(Track, Track.album_id == Album.id)
        .join(PlaylistTrack, PlaylistTrack.track_id == Track.id)
        .where(PlaylistTrack.playlist_id == playlist_id)
        .group_by(Album.id, Album.name)
        .order_by(hits.desc(), Album.name.asc(), Album.id.asc())
        .limit(size)
    )
    rows = await session.execute(stmt)
    return [
        CoverCandidate(
            album_id=int(album_id), album_name=name or "", tracks=int(count)
        )
        for album_id, name, count in rows.all()
    ]


async def cover_choice(session: AsyncSession, playlist_id: int) -> CoverChoice | None:
    """The stored cover choice for a playlist, or ``None`` when there is none.

    The album's name comes back with the choice (an outer join, so a choice
    whose album has left the catalogue still reads) — the page needs it to
    describe what is on the card.
    """
    stmt = (
        select(
            PlaylistCover.source,
            PlaylistCover.album_id,
            PlaylistCover.image_mime,
            PlaylistCover.image_bytes,
            PlaylistCover.updated_at,
            Album.name,
        )
        .outerjoin(Album, Album.id == PlaylistCover.album_id)
        .where(PlaylistCover.playlist_id == playlist_id)
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        return None
    source, album_id, mime, stored_bytes, updated_at, album_name = row
    return CoverChoice(
        source=str(source),
        album_id=int(album_id) if album_id is not None else None,
        album_name=album_name,
        image_mime=mime,
        image_bytes=int(stored_bytes) if stored_bytes is not None else None,
        updated_at=updated_at,
    )


async def cover_image_bytes(
    session: AsyncSession, playlist_id: int
) -> tuple[bytes, str] | None:
    """An uploaded cover's bytes and type, or ``None`` when there is not one.

    The bytes are read only on the image route, which is the one place that has
    to have them; every other reader (:func:`cover_choice`) sees the stored size
    instead of pulling a 2 MB column into a page render.
    """
    stmt = select(
        PlaylistCover.source, PlaylistCover.image_data, PlaylistCover.image_mime
    ).where(PlaylistCover.playlist_id == playlist_id)
    row = (await session.execute(stmt)).first()
    if row is None:
        return None
    source, data, mime = row
    if source != COVER_SOURCE_UPLOAD or data is None:
        return None
    stored_mime = mime if mime in UPLOAD_MIME_TYPES else "application/octet-stream"
    return bytes(data), stored_mime


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


async def is_candidate(
    session: AsyncSession, playlist_id: int, album_id: int
) -> bool:
    """Whether *album_id* is artwork this playlist already holds.

    This is the acceptance line's own invariant, enforced rather than assumed:
    a cover may be chosen *from candidate artwork already in the DB*, so an
    album the playlist does not contain is refused (the page says which album
    and why) instead of being stored as a cover nobody can reproduce.
    """
    stmt = (
        select(Album.id)
        .join(Track, Track.album_id == Album.id)
        .join(PlaylistTrack, PlaylistTrack.track_id == Track.id)
        .where(PlaylistTrack.playlist_id == playlist_id, Album.id == album_id)
        .limit(1)
    )
    found = await session.execute(stmt)
    return found.first() is not None


async def set_album_cover(
    session: AsyncSession, playlist_id: int, album_id: int
) -> bool:
    """Choose *album_id* as the playlist's cover; ``False`` when it is not a candidate.

    ``False`` is not an error state: it is the answer to "is this artwork the
    playlist already has", and the caller turns it into a refusal the user can
    read.
    """
    if not await is_candidate(session, playlist_id, album_id):
        return False
    await _store(
        session,
        playlist_id,
        source=COVER_SOURCE_ALBUM,
        album_id=album_id,
        image_data=None,
        image_mime=None,
        image_bytes=None,
    )
    return True


async def set_upload_cover(
    session: AsyncSession, playlist_id: int, data: bytes, mime: str
) -> None:
    """Store an uploaded image as the playlist's cover.

    The caller has already checked it with :func:`upload_rejection`; the type
    stored is the one sniffed from the bytes, so a mismatch with the client's
    declared type cannot reach the schema.
    """
    await _store(
        session,
        playlist_id,
        source=COVER_SOURCE_UPLOAD,
        album_id=None,
        image_data=data,
        image_mime=mime,
        image_bytes=len(data),
    )


async def clear_cover(session: AsyncSession, playlist_id: int) -> bool:
    """Drop the choice, returning the playlist to the generated cover.

    ``True`` when a row was there to delete.  A playlist that never had one is
    not an error — it is already showing the generated cover.
    """
    row = await session.get(PlaylistCover, playlist_id)
    if row is None:
        return False
    await session.delete(row)
    await session.flush()
    return True


async def _store(session: AsyncSession, playlist_id: int, **fields: object) -> None:
    """Upsert the playlist's one cover row.

    ``updated_at`` is written on update as well as on insert: it is the image
    route's validator, and a changed cover whose timestamp did not move would
    keep serving the old bytes from a cache.  (The column's ``server_default``
    only fires on insert.)
    """
    row = await session.get(PlaylistCover, playlist_id)
    if row is None:
        session.add(PlaylistCover(playlist_id=playlist_id, **fields))
    else:
        for name, value in fields.items():
            setattr(row, name, value)
        row.updated_at = datetime.now(UTC)
    await session.flush()
