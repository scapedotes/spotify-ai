"""EnrichmentPipeline orchestrator — coordinates lyrics + cultural + vibe + stats enrichment.

Usage::

    pipeline = EnrichmentPipeline()
    result = await pipeline.run_all(session=async_session, mode="all", limit=100)
    print(f"Processed {result.tracks_processed} tracks")

The pipeline can be triggered manually via CLI (``spotify-ai enrich``), API
(``POST /api/enrich/...``), or automatically via
:class:`spotify_ai.services.background_scheduler.BackgroundScheduler` (opt-in
via ``ENRICHMENT_SCHEDULER_ENABLED=true``).
"""

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.caching import invalidate_on_write
from spotify_ai.config.settings import Settings
from spotify_ai.db.queries import (
    get_tracks_needing_audio_features,
    get_tracks_needing_enrichment,
    get_tracks_needing_vibe_vectors,
)
from spotify_ai.enrichment.audio_feature_service import AudioFeatureService
from spotify_ai.enrichment.cultural_service import CulturalService
from spotify_ai.enrichment.lyrics_service import LyricsService
from spotify_ai.enrichment.pass_ledger import PassLedger
from spotify_ai.enrichment.scrapers.scraper_service import ScraperService
from spotify_ai.enrichment.track_stats_service import TrackStatsService
from spotify_ai.enrichment.vibe_vector_service import VibeVectorService


logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------


@dataclass
class EnrichmentResult:
    """Summary of an enrichment pipeline run."""

    tracks_processed: int = 0
    lyrics_enriched: int = 0
    cultural_enriched: int = 0
    vibe_enriched: int = 0
    #: Tracks the vibe pass looked at — separate from ``tracks_processed``,
    #: which counts the text-enrichment pass.
    vibe_tracks_seen: int = 0
    tracks_stats_updated: int = 0
    scraper_references_stored: int = 0
    scraper_errors: int = 0
    audio_enriched: int = 0
    #: Tracks the audio pass looked at — the third work list, and the one that
    #: used to leave no trace at all.  G-6's ledger sums the work lists into
    #: ``rows_in``, so a pass that could not report its own size was a pass whose
    #: rows-in was silently short.
    audio_tracks_seen: int = 0
    errors: int = 0
    details: list[dict[str, Any]] = field(default_factory=list)
    tracks_vibe_details: list[dict[str, Any]] = field(default_factory=list)
    tracks_audio_details: list[dict[str, Any]] = field(default_factory=list)
    scraper_details: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------


def _changed_rows(result: EnrichmentResult) -> bool:
    """Whether an enrichment run wrote a column a cached reader could select.

    Named fields only — ``errors`` and ``scraper_errors`` are not writes, and
    ``scraper_references_stored`` lands in the scraper-reference table, which no
    cached analytics query selects.
    """
    return bool(
        result.lyrics_enriched
        or result.cultural_enriched
        or result.vibe_enriched
        or result.tracks_stats_updated
        or result.audio_enriched
    )


def _duration_seconds(value: Any) -> int | None:
    """A track's length in whole seconds, or ``None`` when it is unknown (F-4).

    The lyrics provider's exact signature takes seconds (it matches a length
    within ±2 s), while the catalogue stores milliseconds.  ``None`` is passed
    through rather than turned into 0: "we do not know how long this track is"
    must stay a missing signature field, not a claim that it lasts no time.
    """
    if value is None:
        return None
    try:
        milliseconds = int(value)
    except TypeError, ValueError:
        return None
    if milliseconds <= 0:
        return None
    return int(round(milliseconds / 1000))


class EnrichmentPipeline:
    """Orchestrate lyrics, cultural, vibe, audio, and stats enrichment across tracks.

    Processes tracks in configurable batches with a delay between batches
    to respect external API rate limits.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        lyrics_service: LyricsService | None = None,
        cultural_service: CulturalService | None = None,
        vibe_vector_service: VibeVectorService | None = None,
        track_stats_service: TrackStatsService | None = None,
        scraper_service: ScraperService | None = None,
        audio_feature_service: AudioFeatureService | None = None,
    ) -> None:
        """Initialize the pipeline.

        Args:
            settings: App settings.
            lyrics_service: Lyrics enrichment service.
            cultural_service: Cultural enrichment service.
            vibe_vector_service: Vibe vector enrichment service.
            track_stats_service: Track stats backfill service.
            scraper_service: External cultural reference scraper orchestrator.
            audio_feature_service: Audio feature extraction service.
        """
        self.settings = settings or Settings()
        self.lyrics_service = lyrics_service or LyricsService(settings=self.settings)
        self.cultural_service = cultural_service or CulturalService(
            settings=self.settings,
        )
        self.vibe_vector_service = vibe_vector_service or VibeVectorService(
            settings=self.settings,
        )
        self.track_stats_service = track_stats_service or TrackStatsService(
            settings=self.settings,
        )
        self.scraper_service = scraper_service or ScraperService(
            settings=self.settings,
        )
        self.audio_feature_service = audio_feature_service or AudioFeatureService(
            settings=self.settings,
        )
        self._batch_size = self.settings.enrichment_batch_size
        self._batch_delay = self.settings.enrichment_batch_delay

    async def run_all(
        self,
        session: AsyncSession,
        mode: str = "all",
        limit: int = 100,
        spotify_token: str | None = None,
        min_plays: int | None = None,
        job_id: str | None = None,
    ) -> EnrichmentResult:
        """Run the enrichment pipeline, and record the pass in the ledger (G-6).

        This is the one door every enrichment trigger comes through — the CLI
        (``spotify-ai enrich``), ``POST /api/enrich``, the in-process
        :class:`~spotify_ai.services.background_scheduler.BackgroundScheduler`
        and the learning loop — which is why the pass is timed and accounted
        *here* rather than in each caller: one row per pass, whichever door it
        used.

        The row is written **after** the passes end (or after one raises): a
        failed pass leaves an ``enrichment_jobs`` row with its ``error`` and a
        ``failed`` verdict, so an errored run is readable on ``/jobs`` without
        opening a log.  Auditing is best-effort and never changes the pass's
        outcome — the result is returned, and the exception re-raised, exactly
        as before.

        Args:
            session: An async SQLAlchemy session (already acquired).
            mode: ``"all"`` | ``"lyrics"`` | ``"cultural"`` | ``"vibe"`` | ``"stats"`` | ``"scraper"`` | ``"audio"``
            limit: Max tracks to process.
            spotify_token: Optional Spotify Bearer token.
            min_plays: Skip tracks played fewer times than this.  Defaults to
                ``settings.enrichment_min_plays``; the work list is ordered by
                play count either way, so a bounded run always spends its LLM
                calls on the most-listened tracks first.
            job_id: The ``enrichment_jobs`` row this pass belongs to, when the
                caller created one to poll (``POST /api/enrich``).  The ledger
                then updates that row instead of adding a second one.

        Returns:
            An ``EnrichmentResult`` with counts.
        """
        ledger = PassLedger(mode=mode, limit=limit, job_id=job_id)
        try:
            result = await self._run_passes(
                session=session,
                mode=mode,
                limit=limit,
                spotify_token=spotify_token,
                min_plays=min_plays,
            )
        except Exception as exc:
            await ledger.failed(session, exc)
            raise
        await ledger.finished(session, result)
        return result

    async def _run_passes(
        self,
        session: AsyncSession,
        mode: str = "all",
        limit: int = 100,
        spotify_token: str | None = None,
        min_plays: int | None = None,
    ) -> EnrichmentResult:
        """Run every pass the mode enables and return their tallies.

        The body of the pipeline, without the ledger: a caller that needs the
        counts but not a recorded pass (a probe, a backfill's own bookkeeping)
        can call this directly, and :meth:`run_all` wraps it with the pass's
        timing, cost and verdict.
        """
        result = EnrichmentResult()
        min_plays = (
            self.settings.enrichment_min_plays if min_plays is None else min_plays
        )

        # 0. Track stats backfill (bulk SQL — runs unconditionally for affected modes)
        do_stats = mode in ("all", "stats")
        if do_stats:
            try:
                updated = await self.track_stats_service.backfill(session)
                result.tracks_stats_updated = updated
                if updated:
                    logger.info("Track stats backfill updated %d rows", updated)
                else:
                    logger.info("No rows needed track stats backfill")
            except Exception:
                logger.exception("Track stats backfill failed")
                result.errors += 1

        # 1. Fetch tracks needing lyrics / cultural enrichment
        has_text_mode = mode in ("all", "lyrics", "cultural")
        if has_text_mode:
            tracks = await self._fetch_pending_tracks(
                session, mode=mode, limit=limit, min_plays=min_plays
            )
            if tracks:
                logger.info(
                    "Found %d tracks needing lyrics/cultural enrichment", len(tracks)
                )

                # Process in batches
                for batch_start in range(0, len(tracks), self._batch_size):
                    batch = tracks[batch_start : batch_start + self._batch_size]
                    await self._process_batch(session, batch, mode, result)
                    if batch_start + self._batch_size < len(tracks):
                        await asyncio.sleep(self._batch_delay)
            else:
                logger.info("No tracks need lyrics/cultural enrichment")

        # 1b. External cultural reference scrapers ("scraper" mode or included in "all").
        do_scrape = mode in ("all", "scraper")
        if do_scrape:
            try:
                scraper_result = await self.scraper_service.run_all(
                    session=session,
                    limit=limit,
                )
                result.scraper_references_stored = scraper_result.references_stored
                result.scraper_errors = scraper_result.errors
                result.scraper_details = scraper_result.details
                if scraper_result.references_stored:
                    logger.info(
                        "External scrapers stored %d references",
                        scraper_result.references_stored,
                    )
                if scraper_result.errors:
                    logger.warning(
                        "External scrapers had %d errors",
                        scraper_result.errors,
                    )
            except Exception:
                logger.exception("External scraper phase failed")
                result.errors += 1

        # 2. Vibe vector enrichment (separate pass after text enrichment)
        do_vibe = mode in ("all", "vibe")
        if do_vibe:
            await self._process_vibe_tracks(
                session=session,
                limit=limit,
                result=result,
                min_plays=min_plays,
            )

        # 3. Audio feature enrichment
        do_audio = mode in ("all", "audio")
        if do_audio:
            await self._process_audio_tracks(
                session=session,
                limit=limit,
                result=result,
                spotify_token=spotify_token,
            )

        # 4. Invalidate what the writes changed (I-10)
        #
        # The enrichment passes write lyrics, cultural tags, vibe vectors, audio
        # features and the track-stat columns — every one of them a column a
        # cached analytics query can select.  The invalidation is here, once per
        # run, and not inside the per-track services: those commit per track, and
        # clearing the cache (and its data-anchor probe) once per track of a
        # batch would be a cold-start generator with extra steps.  Guarded on
        # "did this run actually change a field", so an idle pass leaves the
        # cache warm.
        if _changed_rows(result):
            invalidate_on_write("enrichment.run_all")

        return result

    # ── Internal ──────────────────────────────────────────────────────────

    async def _fetch_pending_tracks(
        self,
        session: AsyncSession,
        mode: str = "all",
        limit: int = 100,
        min_plays: int = 1,
    ) -> list[dict[str, Any]]:
        """Query for tracks that need enrichment, most-played first."""
        query = get_tracks_needing_enrichment(
            limit=limit, mode=mode, min_plays=min_plays
        )
        result = await session.execute(query)
        rows = result.fetchall()
        return [row._asdict() for row in rows]

    async def _process_batch(
        self,
        session: AsyncSession,
        batch: list[dict[str, Any]],
        mode: str,
        result: EnrichmentResult,
    ) -> None:
        """Process a batch of tracks through enrichment services."""
        for track in batch:
            track_id = track["id"]
            track_name = track["track_name"]
            artist_name = track["artist_name"]

            try:
                await self._process_track(
                    session,
                    track_id,
                    track_name,
                    artist_name,
                    mode,
                    result,
                    album_name=track.get("album_name"),
                    duration_seconds=_duration_seconds(track.get("duration_ms")),
                )
            except Exception:
                logger.exception("Error enriching track %d", track_id)
                result.errors += 1

    async def _process_track(
        self,
        session: AsyncSession,
        track_id: int,
        track_name: str,
        artist_name: str,
        mode: str,
        result: EnrichmentResult,
        *,
        album_name: str | None = None,
        duration_seconds: int | None = None,
    ) -> None:
        """Enrich a single track via lyrics and/or cultural services."""
        result.tracks_processed += 1
        updates: list[str] = []
        params: dict[str, Any] = {"track_id": track_id}

        # ── Lyrics ──────────────────────────────────────────────────────
        do_lyrics = mode in ("all", "lyrics")
        if do_lyrics:
            try:
                score, _lyrics = await self.lyrics_service.enrich_track(
                    track_id,
                    track_name,
                    artist_name,
                    album_name=album_name,
                    duration_seconds=duration_seconds,
                    session=session,
                )
                if score is not None:
                    updates.append("lyrical_sentiment_score = :score")
                    params["score"] = score
                    result.lyrics_enriched += 1
            except Exception:
                logger.exception("Lyrics enrichment failed for track %d", track_id)
                result.errors += 1

        # ── Cultural ────────────────────────────────────────────────────
        do_cultural = mode in ("all", "cultural")
        if do_cultural:
            try:
                tags = await self.cultural_service.enrich_artist(artist_name)
                if tags:
                    # The column is json: a raw text() bind carries the Python
                    # list as a scalar, so serialise it and cast explicitly.
                    updates.append("cultural_relevance_tags = CAST(:tags AS json)")
                    params["tags"] = json.dumps(tags)
                    result.cultural_enriched += 1
            except Exception:
                logger.exception("Cultural enrichment failed for track %d", track_id)
                result.errors += 1

        # ── Sync timestamp ──────────────────────────────────────────────
        if updates:
            updates.append("last_external_sync = :now")
            params["now"] = datetime.now(UTC)

            sql = f"""
                UPDATE tracks
                SET {", ".join(updates)}
                WHERE id = :track_id
            """
            await session.execute(text(sql), params)
            result.details.append(
                {
                    "track_id": track_id,
                    "track_name": track_name,
                    "artist_name": artist_name,
                    "updates": [u.split("=")[0].strip() for u in updates if "=" in u],
                }
            )

        await session.commit()

    async def _fetch_pending_vibe_tracks(
        self,
        session: AsyncSession,
        limit: int = 100,
        min_plays: int = 1,
    ) -> list[dict[str, Any]]:
        """Query for tracks that need vibe vectors, most-played first."""
        query = get_tracks_needing_vibe_vectors(limit=limit, min_plays=min_plays)
        result = await session.execute(query)
        rows = result.fetchall()
        return [row._asdict() for row in rows]

    async def _process_vibe_tracks(
        self,
        session: AsyncSession,
        limit: int,
        result: EnrichmentResult,
        min_plays: int = 1,
    ) -> None:
        """Fetch tracks needing vibe vectors and enrich them."""
        vibe_tracks = await self._fetch_pending_vibe_tracks(
            session=session,
            limit=limit,
            min_plays=min_plays,
        )
        if not vibe_tracks:
            logger.info("No tracks need vibe vectors")
            return

        logger.info("Found %d tracks needing vibe vectors", len(vibe_tracks))
        result.vibe_tracks_seen += len(vibe_tracks)

        for batch_start in range(0, len(vibe_tracks), self._batch_size):
            batch = vibe_tracks[batch_start : batch_start + self._batch_size]
            for track in batch:
                track_id = track["id"]
                track_name = track["track_name"]
                artist_name = track["artist_name"]
                try:
                    vector = await self.vibe_vector_service.enrich_track(
                        track_id=track_id,
                        track_name=track_name,
                        artist_name=artist_name,
                        session=session,
                    )
                    if vector is not None:
                        result.vibe_enriched += 1
                        result.tracks_vibe_details.append(
                            {
                                "track_id": track_id,
                                "track_name": track_name,
                                "artist_name": artist_name,
                            },
                        )
                except Exception:
                    logger.exception(
                        "Vibe enrichment failed for track %d",
                        track_id,
                    )
                    result.errors += 1

            if batch_start + self._batch_size < len(vibe_tracks):
                await asyncio.sleep(self._batch_delay)

    async def _fetch_pending_audio_tracks(
        self,
        session: AsyncSession,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Query for tracks that need audio features."""
        query = get_tracks_needing_audio_features(limit=limit)
        result = await session.execute(query)
        rows = result.fetchall()
        return [row._asdict() for row in rows]

    async def _process_audio_tracks(
        self,
        session: AsyncSession,
        limit: int,
        result: EnrichmentResult,
        spotify_token: str | None = None,
    ) -> None:
        """Fetch tracks needing audio features and enrich them."""
        audio_tracks = await self._fetch_pending_audio_tracks(
            session,
            limit=limit,
        )
        result.audio_tracks_seen = len(audio_tracks)
        if not audio_tracks:
            logger.info("No tracks need audio features")
            return

        logger.info("Found %d tracks needing audio features", len(audio_tracks))

        for batch_start in range(0, len(audio_tracks), self._batch_size):
            batch = audio_tracks[batch_start : batch_start + self._batch_size]
            for track in batch:
                track_id = track["id"]
                track_name = track["track_name"]
                artist_name = track["artist_name"]
                spotify_uri = track.get("spotify_uri")
                try:
                    res = await self.audio_feature_service.enrich_track(
                        track_id=track_id,
                        track_name=track_name,
                        artist_name=artist_name,
                        session=session,
                        spotify_token=spotify_token,
                        spotify_uri=spotify_uri,
                    )
                    if res:
                        result.audio_enriched += 1
                        result.tracks_audio_details.append(
                            {
                                "track_id": track_id,
                                "track_name": track_name,
                                "artist_name": artist_name,
                            }
                        )
                except Exception:
                    logger.exception(
                        "Audio feature enrichment failed for track %d",
                        track_id,
                    )
                    result.errors += 1

            if batch_start + self._batch_size < len(audio_tracks):
                await asyncio.sleep(self._batch_delay)
