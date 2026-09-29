"""Our own lyrics cache (roadmap F-4) — the table, not the provider.

The roadmap's clause is exact: *"cached in our own table"*, and the cache
*"records provider and fetched_at"*.  That is what every write here carries:

* ``provider`` — ``lrclib`` for every lyric (and ``llm:<model>`` for a
  translation), so a lyric's origin survives the provider being swapped;
* ``provider_id`` and ``match_kind`` — which record answered, and whether the
  exact signature (``/api/get``) or the name search (``/api/search``) found it;
* ``fetched_at`` — written by the database's clock on every fetch, including a
  re-fetch, so "when did we ask" is a stored fact rather than something
  re-derived from a log;
* ``fetch_status`` — ``found``, ``not_found``, ``rate_limited`` or ``error``,
  with ``retry_after_seconds`` and ``detail`` when they apply.  A negative
  answer is cached *because it is an answer*: it is what lets the pane say
  "LRCLIB has no lyric for this track" without asking again, and it is kept
  apart from "we were not allowed to ask".

Nothing here commits — the session's owner does, exactly as
:mod:`spotify_ai.db.playlist_copies` leaves it.
"""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.db.models import TrackLyrics, TrackLyricsTranslation
from spotify_ai.lyrics.lrclib import LyricPayload
from spotify_ai.lyrics.pane import LyricsRecord, TranslationRecord

logger = logging.getLogger(__name__)


def _as_lines(value: object) -> tuple[str, ...]:
    """A stored translation as a tuple of strings, whatever JSON holds."""
    if isinstance(value, list):
        return tuple(item for item in value if isinstance(item, str))
    return ()


async def read_lyrics(session: AsyncSession, track_id: int) -> LyricsRecord | None:
    """The cached lyric for one track, or ``None`` when we have never asked.

    ``None`` and a ``not_found`` row are deliberately different answers, the
    same distinction :mod:`spotify_ai.db.playlist_copies` draws: ``None`` means
    the pane has not fetched yet (and may offer to), while ``not_found`` means
    the provider was asked and had nothing (and the pane says so).
    """
    row = (
        await session.execute(
            select(TrackLyrics).where(TrackLyrics.track_id == int(track_id))
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    return LyricsRecord(
        track_id=int(row.track_id),
        provider=row.provider,
        fetch_status=row.fetch_status,
        fetched_at=row.fetched_at,
        provider_id=row.provider_id,
        match_kind=row.match_kind or "exact",
        instrumental=bool(row.instrumental),
        plain_lyrics=row.plain_lyrics,
        synced_lyrics=row.synced_lyrics,
        retry_after_seconds=row.retry_after_seconds,
        detail=row.detail,
    )


async def read_translation(
    session: AsyncSession, track_id: int, lang: str
) -> TranslationRecord | None:
    """A stored translation of one track's lyric into one language."""
    row = (
        await session.execute(
            select(TrackLyricsTranslation).where(
                TrackLyricsTranslation.track_id == int(track_id),
                TrackLyricsTranslation.lang == lang,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    return TranslationRecord(
        track_id=int(row.track_id),
        lang=row.lang,
        lines=_as_lines(row.lines),
        provider=row.provider,
        mode=row.mode or "synced",
        created_at=row.created_at,
    )


async def write_lyrics(
    session: AsyncSession, track_id: int, payload: LyricPayload
) -> LyricsRecord:
    """Store one lookup's answer — ``provider``, ``fetched_at`` and all.

    An upsert: one row per track, because "what are this track's lyrics" is one
    fact, and a re-fetch (the pane's button, or a provider that once said no)
    replaces it and moves ``fetched_at`` forward.  The ``provider`` and
    ``match_kind`` are columns rather than comments so a future second provider
    cannot silently overwrite the provenance of the first.
    """
    values = {
        "track_id": int(track_id),
        "provider": payload.provider,
        "provider_id": payload.provider_id,
        "match_kind": payload.match_kind,
        "instrumental": payload.instrumental,
        "has_synced": payload.has_synced,
        "plain_lyrics": payload.plain_lyrics,
        "synced_lyrics": payload.synced_lyrics,
        "fetch_status": payload.status,
        "retry_after_seconds": payload.retry_after_seconds,
        "detail": payload.detail,
    }
    statement = pg_insert(TrackLyrics).values(**values)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[TrackLyrics.track_id],
            set_={
                **{key: value for key, value in values.items() if key != "track_id"},
                "fetched_at": _now(),
            },
        )
    )
    stored = await read_lyrics(session, track_id)
    if stored is None:  # pragma: no cover - the upsert above just wrote it
        raise RuntimeError(f"the lyrics row for track {track_id} did not persist")
    return stored


async def write_translation(
    session: AsyncSession,
    track_id: int,
    lang: str,
    lines: Sequence[str],
    provider: str,
    *,
    mode: str = "synced",
) -> TranslationRecord:
    """Store one translation, keyed on ``(track_id, lang)``.

    The translation is a child of the lyric row (``ON DELETE CASCADE``): a
    translation of a lyric we no longer have is not a fact about anything.
    ``mode`` records which line set was translated (the timed lines, or the plain
    ones after the degradation) — translating again in another mode replaces it,
    exactly as re-fetching replaces a lyric.
    """
    values = {
        "track_id": int(track_id),
        "lang": lang,
        "lines": list(lines),
        "provider": provider,
        "mode": mode,
    }
    statement = pg_insert(TrackLyricsTranslation).values(**values)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[
                TrackLyricsTranslation.track_id,
                TrackLyricsTranslation.lang,
            ],
            set_={
                "lines": list(lines),
                "provider": provider,
                "mode": mode,
                "created_at": _now(),
            },
        )
    )
    stored = await read_translation(session, track_id, lang)
    if stored is None:  # pragma: no cover - the upsert above just wrote it
        raise RuntimeError(
            f"the {lang} translation for track {track_id} did not persist"
        )
    return stored


async def drop_lyrics(session: AsyncSession, track_id: int) -> None:
    """Forget one track's lyric and every translation of it."""
    row = (
        await session.execute(
            select(TrackLyrics).where(TrackLyrics.track_id == int(track_id))
        )
    ).scalar_one_or_none()
    if row is None:
        return
    await session.delete(row)


def _now() -> datetime:
    """The clock the cache stamps a row with, in UTC."""
    return datetime.now(tz=UTC)
