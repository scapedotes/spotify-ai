"""Second genre source behind a cache, with a provenance row per genre (F-13).

KI-011 is Spotify's ceiling: 1,620 played artists whose ``artists.genres`` came
back empty after the Spotify genre backfill drained its queue.  This service is
the fallback — it walks exactly those artists, asks a second source
(:mod:`spotify_ai.enrichment.genre_sources`) for genres, and records *where each
genre came from* in ``genre.artist_genre_source``.

Three properties, each one an acceptance criterion:

Provenance
    Every genre string in ``artists.genres`` has a row in
    ``genre.artist_genre_source`` naming its source — ``spotify`` for what
    Spotify returned, the second source's name for the gap it filled.
    :meth:`GenreProvenanceService.provenance_summary` reports the count of genre
    strings that have no provenance row; it is 0.

Rate-limit aware
    The source declares its ceiling (``min_interval_seconds``); the service
    sleeps the difference between calls, and the provider honours ``Retry-After``
    on a 429/503 instead of hammering the API.

Resumable
    The cache row *is* the cursor.  A row exists exactly when the source was
    asked, ``expires_at`` decides how long the answer is trusted, and an artist
    with a fresh row is not in the pending queue at all.  So an interrupted run
    is continued by the next one, and a crash costs at most one artist.
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from spotify_ai.config.settings import Settings
from spotify_ai.db.models import (
    Artist,
    ArtistGenreSource,
    GenreSourceCache,
    LearningRun,
    ListeningHistory,
    SyncState,
    Track,
)
from spotify_ai.enrichment.genre_sources import (
    BaseGenreSource,
    GenreSourceUnavailable,
    configured_source,
    normalize_artist_key,
)

logger = logging.getLogger(__name__)

#: The provenance label for Spotify's own genres.
SPOTIFY_SOURCE = "spotify"
#: ``sync_state`` key one secondary-genre run records its outcome under.
SECONDARY_SOURCE_KEY = "artist_genres_secondary"


def play_counts_subquery(min_plays: int) -> Any:
    """Per-artist play counts, restricted to artists at or above *min_plays*.

    Identical in intent to :meth:`SpotifyIngestService._play_counts_subquery`:
    plays come from ``listening_history``, not from the size of the local
    library, because an artist heard ninety times off one imported album is a
    real listening target while five unplayed rows in ``tracks`` are not.
    """
    return (
        select(
            Track.artist_id.label("artist_id"),
            func.count(ListeningHistory.id).label("plays"),
        )
        .join(ListeningHistory, ListeningHistory.track_id == Track.id)
        .where(Track.artist_id.is_not(None))
        .group_by(Track.artist_id)
        .having(func.count(ListeningHistory.id) >= min_plays)
        .subquery()
    )


def artist_key_expression() -> Any:
    """The SQL twin of :func:`normalize_artist_key` for a ``name`` column.

    Case-folded and whitespace-collapsed, so the value the service writes as a
    cache key is the value the pending query matches on.
    """
    return func.regexp_replace(func.lower(func.btrim(Artist.name)), r"\s+", " ", "g")


def _as_aware(value: datetime | None) -> datetime | None:
    """Return *value* as UTC-aware (the column is ``timestamptz``; tests are not)."""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


@dataclass
class SecondSourceResult:
    """What one secondary-genre run did."""

    status: str = "success"
    source: str = ""
    artists_checked: int = 0
    artists_filled: int = 0
    genres_recorded: int = 0
    cache_hits: int = 0
    lookups: int = 0
    empties: int = 0
    errors: int = 0
    waited_seconds: float = 0.0
    details: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        payload = {
            key: value for key, value in self.__dict__.items() if key not in {"details"}
        }
        payload["waited_seconds"] = round(self.waited_seconds, 3)
        return payload


class GenreProvenanceService:
    """Fill played-but-genreless artists from a second source, with provenance."""

    def __init__(
        self,
        db: Session,
        source: BaseGenreSource | None = None,
        settings: Settings | None = None,
        sleeper: Any = None,
        clock: Any = None,
    ) -> None:
        """*source* may be None for the provenance half: labelling the genres
        that are already stored needs no external source and calls none."""
        self.db = db
        self.source = source
        self.settings = settings or Settings()
        self._sleep = sleeper or time.sleep
        #: Monotonic clock, injectable so the spacing rule can be asserted
        #: exactly instead of by wall-clock coincidence.
        self._clock = clock or time.monotonic
        self._last_call_at: float | None = None
        self._waited = 0.0

    def _require_source(self) -> BaseGenreSource:
        """The configured source, or a loud refusal (never a silent no-op)."""
        if self.source is None:
            raise GenreSourceUnavailable(
                "this operation asks a second genre source; set "
                "SECOND_GENRE_SOURCE (off | musicbrainz | lastfm | discogs)"
            )
        return self.source

    # -- construction ------------------------------------------------------

    @classmethod
    def configured(
        cls,
        db: Session,
        settings: Settings | None = None,
        sleeper: Any = None,
    ) -> "GenreProvenanceService | None":
        """The service for ``SECOND_GENRE_SOURCE``, or None when it is off."""
        settings = settings or Settings()
        source = configured_source(settings=settings, sleeper=sleeper)
        if source is None:
            return None
        return cls(db, source, settings=settings, sleeper=sleeper)

    # -- the queue ---------------------------------------------------------

    def pending_statement(
        self,
        min_plays: int | None = None,
        max_artists: int = 0,
        now: datetime | None = None,
    ) -> Any:
        """Played artists with no genres, minus the ones the source cannot help.

        "Played" means at least ``min_plays`` plays in ``listening_history``;
        "no genres" means ``artists.genres`` is an empty array — artists that
        Spotify answered are not here.  An artist whose fresh cache row says the
        source had *nothing* (``empty``) or failed (``error``, inside its
        backoff) is excluded, which is what makes the queue drain instead of
        re-walking the same cached head on every run; a fresh ``found`` row does
        not exclude the artist, because the answer it holds is applied to every
        row with that name without spending a request.
        """
        min_plays = (
            self.settings.second_genre_min_plays if min_plays is None else min_plays
        )
        now = now or datetime.now(UTC)
        plays = play_counts_subquery(min_plays)
        # A fresh cache row only *removes* an artist from the queue when it says
        # the source had nothing to give (``empty``) or failed (``error``, held
        # back for the backoff window).  A ``found`` row is the opposite: the
        # answer already exists, so the artist stays pending and is filled from
        # the cache with no request.  That matters because one artist *name* can
        # belong to several ``artists`` rows (the imports create them), and a
        # lookup for one of them answers all of them.
        answered_with_nothing = (
            select(GenreSourceCache.artist_key)
            .where(GenreSourceCache.source == self._require_source().name)
            .where(GenreSourceCache.artist_key == artist_key_expression())
            .where(GenreSourceCache.status.in_(("empty", "error")))
            .where(GenreSourceCache.expires_at.is_not(None))
            .where(GenreSourceCache.expires_at > now)
            .exists()
        )
        stmt = (
            select(Artist)
            .join(plays, plays.c.artist_id == Artist.id)
            .where(func.coalesce(func.jsonb_array_length(Artist.genres), 0) == 0)
            .where(~answered_with_nothing)
            .order_by(plays.c.plays.desc(), Artist.id)
        )
        if max_artists:
            stmt = stmt.limit(max_artists)
        return stmt

    def pending_count(
        self, min_plays: int | None = None, now: datetime | None = None
    ) -> int:
        """How many artists are still waiting to be asked."""
        subquery = self.pending_statement(min_plays=min_plays, now=now).subquery()
        return int(
            self.db.execute(select(func.count()).select_from(subquery)).scalar() or 0
        )

    # -- the acceptance metric --------------------------------------------

    def genreless_played_count(self, min_plays: int | None = None) -> int:
        """The KI-011 number: played artists whose ``genres`` is empty."""
        min_plays = (
            self.settings.second_genre_min_plays if min_plays is None else min_plays
        )
        plays = play_counts_subquery(min_plays)
        return int(
            self.db.execute(
                select(func.count(Artist.id))
                .join(plays, plays.c.artist_id == Artist.id)
                .where(func.coalesce(func.jsonb_array_length(Artist.genres), 0) == 0)
            ).scalar()
            or 0
        )

    # -- provenance --------------------------------------------------------

    def record_provenance(
        self,
        artist_id: int,
        genres: Any,
        source: str,
        now: datetime | None = None,
        confidence: float | None = None,
    ) -> int:
        """Upsert one provenance row per genre.  Returns the number of rows.

        The genre string is stored exactly as written in ``artists.genres`` so
        the audit join is a plain equality (case-insensitive, because two
        sources can disagree on capitalisation).
        """
        now = now or datetime.now(UTC)
        rows = [
            {
                "artist_id": artist_id,
                "genre": str(genre),
                "source": source,
                "confidence": confidence,
                "updated_at": now,
            }
            for genre in dict.fromkeys(genres or [])
            if str(genre).strip()
        ]
        if not rows:
            return 0
        stmt = insert(ArtistGenreSource).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=["artist_id", "genre"],
            set_={
                "source": stmt.excluded.source,
                "confidence": stmt.excluded.confidence,
                "updated_at": stmt.excluded.updated_at,
            },
        )
        self.db.execute(stmt)
        return len(rows)

    def backfill_spotify_provenance(self) -> int:
        """Give every already-stored genre its ``spotify`` provenance row.

        Idempotent: ``ON CONFLICT DO NOTHING`` means a rerun changes nothing and
        a genre a second source later claims keeps its provenance.
        """
        result = self.db.execute(
            text(
                """
                INSERT INTO genre.artist_genre_source
                    (artist_id, genre, source, updated_at)
                SELECT DISTINCT a.id, g.genre, :source, now()
                FROM artists a
                CROSS JOIN LATERAL jsonb_array_elements_text(a.genres) AS g(genre)
                WHERE jsonb_typeof(a.genres) = 'array'
                ON CONFLICT (artist_id, genre) DO NOTHING
                """
            ),
            {"source": SPOTIFY_SOURCE},
        )
        self.db.commit()
        return int(result.rowcount or 0)

    def provenance_summary(self) -> dict[str, Any]:
        """Genre strings vs the provenance rows that explain them.

        ``missing`` is the acceptance criterion: 0 means every genre row says
        where it came from.
        """
        row = self.db.execute(
            text(
                """
                WITH genre_rows AS (
                    SELECT DISTINCT a.id AS artist_id, lower(g.genre) AS genre
                    FROM artists a
                    CROSS JOIN LATERAL jsonb_array_elements_text(a.genres) AS g(genre)
                    WHERE jsonb_typeof(a.genres) = 'array'
                )
                SELECT
                    (SELECT count(*) FROM genre_rows) AS genre_rows,
                    (SELECT count(*) FROM genre_rows gr WHERE EXISTS (
                        SELECT 1 FROM genre.artist_genre_source p
                        WHERE p.artist_id = gr.artist_id
                          AND lower(p.genre) = gr.genre
                    )) AS with_provenance
                """
            )
        ).one()
        by_source = {
            str(source): int(count)
            for source, count in self.db.execute(
                text(
                    "SELECT source, count(*) FROM genre.artist_genre_source "
                    "GROUP BY source ORDER BY count(*) DESC, source"
                )
            ).all()
        }
        genre_rows = int(row.genre_rows or 0)
        with_provenance = int(row.with_provenance or 0)
        return {
            "genre_rows": genre_rows,
            "with_provenance": with_provenance,
            "missing": genre_rows - with_provenance,
            "by_source": by_source,
        }

    # -- cache -------------------------------------------------------------

    def cache_row(self, artist_key: str) -> GenreSourceCache | None:
        return self.db.get(GenreSourceCache, (self._require_source().name, artist_key))

    def _store_cache(
        self,
        artist_key: str,
        status: str,
        genres: list[str],
        expires_at: datetime,
        now: datetime,
        error: str | None = None,
    ) -> GenreSourceCache:
        row = self.cache_row(artist_key)
        if row is None:
            row = GenreSourceCache(
                source=self._require_source().name,
                artist_key=artist_key,
                status=status,
                genres=[],
                attempts=0,
            )
            self.db.add(row)
        row.status = status
        row.genres = list(genres)
        row.attempts = int(row.attempts or 0) + 1
        row.last_error = error
        row.fetched_at = now
        row.expires_at = expires_at
        return row

    # -- pacing ------------------------------------------------------------

    def _pace(self) -> None:
        """Sleep so two calls to the source are never closer than its ceiling.

        The source's own declared ceiling is authoritative; the
        ``SECOND_GENRE_MIN_INTERVAL_SECONDS`` setting can only make the spacing
        *wider*, never tighter than what the API's terms ask for.  Only the
        remainder is slept, so a slow lookup (or a slow database between two
        lookups) already counts towards the spacing.
        """
        interval = max(
            float(self._require_source().min_interval_seconds or 0.0),
            float(self.settings.second_genre_min_interval_seconds or 0.0),
        )
        now = self._clock()
        if self._last_call_at is not None and interval > 0:
            wait = interval - (now - self._last_call_at)
            if wait > 0:
                self._sleep(wait)
                self._waited += wait
        self._last_call_at = self._clock()

    # -- the run -----------------------------------------------------------

    def run(
        self,
        min_plays: int | None = None,
        max_artists: int = 0,
        ttl_days: int | None = None,
        error_backoff_seconds: int | None = None,
        now: datetime | None = None,
        queue: Any = None,
    ) -> SecondSourceResult:
        """Ask the second source about every played-but-genreless artist.

        *queue* overrides which artists are asked — any statement selecting
        ``Artist`` rows.  The default is the pending queue
        (:meth:`pending_statement`), which is a convenience rather than the
        definition of the work.

        Commits per artist, so an interrupt (or a crash) keeps every genre it
        already recorded and the next run continues from the first artist with
        no fresh cache row.
        """
        settings = self.settings
        ttl_days = (
            settings.second_genre_cache_ttl_days if ttl_days is None else ttl_days
        )
        backoff = (
            settings.second_genre_error_backoff_seconds
            if error_backoff_seconds is None
            else error_backoff_seconds
        )
        now = now or datetime.now(UTC)
        if queue is None:
            queue = self.pending_statement(
                min_plays=min_plays, max_artists=max_artists, now=now
            )
        pending = self.db.execute(queue).scalars().all()
        result = SecondSourceResult(
            source=self._require_source().name, artists_checked=len(pending)
        )
        if not pending:
            self._finish(result, now)
            return result

        for artist in pending:
            key = normalize_artist_key(artist.name)
            cached = self.cache_row(key)
            expires = _as_aware(cached.expires_at) if cached else None
            if cached is not None and expires is not None and expires > now:
                # Fresh answer already paid for: reuse it, spend no request.
                result.cache_hits += 1
                usable = [g for g in (cached.genres or []) if str(g).strip()]
                if usable:
                    self._apply(artist, usable, cached.source, now)
                    result.artists_filled += 1
                    result.genres_recorded += len(usable)
                    result.details.append(
                        {
                            "artist": artist.name,
                            "status": "cache",
                            "genres": len(usable),
                        }
                    )
                    self.db.commit()
                elif cached.status == "found":
                    # A "found" row with nothing usable in it would leave this
                    # artist pending forever; the honest state is "empty".
                    cached.status = "empty"
                    cached.genres = []
                    self.db.commit()
                continue

            self._pace()
            try:
                lookup = self._require_source().lookup(artist.name)
            except Exception as exc:  # noqa: BLE001 — one artist must not stop the drain
                result.errors += 1
                logger.warning(
                    "Second genre source failed for %s: %s", artist.name, exc
                )
                with self.db.no_autoflush:
                    self._store_cache(
                        key,
                        "error",
                        [],
                        expires_at=now + timedelta(seconds=backoff),
                        now=now,
                        error=str(exc)[:500],
                    )
                    self.db.commit()
                result.details.append(
                    {"artist": artist.name, "status": "error", "error": str(exc)[:200]}
                )
                continue

            result.lookups += 1
            with self.db.no_autoflush:
                self._store_cache(
                    key,
                    lookup.status,
                    list(lookup.genres),
                    expires_at=now + timedelta(days=ttl_days),
                    now=now,
                )
            if lookup.found:
                self._apply(artist, list(lookup.genres), lookup.source, now)
                result.artists_filled += 1
                result.genres_recorded += len(lookup.genres)
            else:
                result.empties += 1
            result.details.append(
                {
                    "artist": artist.name,
                    "status": lookup.status,
                    "genres": len(lookup.genres),
                }
            )
            self.db.commit()

        self._finish(result, now)
        return result

    def _apply(
        self, artist: Artist, genres: list[str], source: str, now: datetime
    ) -> None:
        """Write the genres onto the artist and their provenance rows."""
        artist.genres = list(genres)
        self.record_provenance(artist.id, genres, source, now=now)

    def _finish(self, result: SecondSourceResult, now: datetime) -> None:
        """Record the outcome in ``sync_state`` and ``learning_runs``.

        Deliberately does *not* count the queue that is left: that is a status
        question (:meth:`pending_count`), and the scheduled run has no reason to
        pay for it.
        """
        result.waited_seconds = self._waited
        try:
            state = self.db.get(SyncState, SECONDARY_SOURCE_KEY)
            if state is None:
                state = SyncState(
                    source=SECONDARY_SOURCE_KEY, items_total=0, details={}
                )
                self.db.add(state)
            state.last_run_at = now
            state.last_status = result.status
            state.items_total = result.artists_filled
            state.last_error = None
            state.details = result.as_dict()
            self.db.add(
                LearningRun(
                    kind="ingest.genres.secondary",
                    status=result.status,
                    started_at=now,
                    finished_at=datetime.now(UTC),
                    items_processed=result.lookups,
                    items_created=result.artists_filled,
                    details=result.as_dict(),
                )
            )
            self.db.commit()
        except Exception as exc:  # noqa: BLE001 — bookkeeping never fails the work
            self.db.rollback()
            logger.warning("Could not record the secondary genre run: %s", exc)

    # -- read-only status --------------------------------------------------

    def status(self) -> dict[str, Any]:
        """Everything the CLI/status view needs, read-only."""
        source = self.source
        return {
            "source": source.name if source else "off",
            "available": bool(source and source.available()),
            "terms": source.terms if source else "no second genre source configured",
            "min_interval_seconds": source.min_interval_seconds if source else 0.0,
            "genreless_played": self.genreless_played_count(),
            "pending": self.pending_count() if source else None,
            "provenance": self.provenance_summary(),
        }
