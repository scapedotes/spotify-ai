"""Audio-feature gap filler — a resumable, idempotent batch job (roadmap C-15).

Why this exists
---------------
KI-018 records that a slice of the **played** catalogue has no ``track_features``
row, so every feature-driven analysis (compatibility, mood, the insight surfaces
that read the 12-D ``feature_vector``) silently skips those plays. This job is
the mechanism that closes that gap in bounded batches and reports — as a counted
number, never an estimate — exactly what it could not close and why.

Design contract
---------------
* **Measured, never assumed.** The gap is counted from the database with SQL
  before and after every run and returned in the result, so the number is the
  database's.
* **Idempotent.** The work list contains only played tracks that have no
  ``track_features`` row, and the write is
  ``INSERT … ON CONFLICT (track_id) DO NOTHING``. A re-run therefore adds
  nothing for tracks that are already enriched — guaranteed twice over.
* **Resumable, batch-at-a-time durable.** Rows are committed once per batch, so a
  crash (or a killed Cloud Run execution) loses at most the batch in flight; the
  next run's work list simply omits what already landed.
* **Honest about failure.** A failing fetch — the whole batch answering HTTP 403
  because the Spotify ``/audio-features`` endpoint is restricted for the app, a
  transport error, or a single track the API reports as unavailable — is
  **skipped and reported**, never fatal and never replaced with fabricated
  values. The job writes only genuine Spotify features.
* **Costed.** Every run is recorded in ``learning_runs`` with its per-reason
  breakdown, so the residual is retrievable from the ledger.

Determining *why* a track is unreachable is deliberately the fetch's job, not a
guess: a canonical 22-char ``spotify:track:`` URI does not prove the track is
still fetchable (it may be deleted, region-locked, or — today — the endpoint may
be closed to the whole app). The reasons the job records are
``endpoint_restricted`` (403), ``unavailable`` (the API returned a null entry),
``fetch_error`` (transport/parse failure) and ``no_spotify_uri`` (a malformed or
local track that can never be fetched).

The default fetcher wraps :class:`spotify_ai.enrichment.audio_feature_service.`
``AudioFeatureService`` and is built **lazily** and is injectable, so no test —
and no import of this module — touches the network or the database.
"""

import asyncio
import logging
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.caching import invalidate_on_write
from spotify_ai.config.settings import Settings
from spotify_ai.core.type_utils import safe_float, safe_str
from spotify_ai.enrichment.audio_feature_service import normalize_12d_vector

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: Tracks fetched between two commits. Bounds what a crash can lose.
DEFAULT_BATCH_SIZE = 100

#: Most tracks one scheduled run will fetch. A bounded slice keeps a run inside a
#: Cloud Run task timeout; the next tick picks the queue up where it stopped.
DEFAULT_RUN_LIMIT = 5000

#: The Spotify Web API audio-features endpoint caps ``ids`` at 100 per request.
SPOTIFY_MAX_IDS_PER_REQUEST = 100

_ENV_LIMIT = "AUDIO_FEATURE_BACKFILL_LIMIT"
_ENV_BATCH_SIZE = "AUDIO_FEATURE_BACKFILL_BATCH_SIZE"

#: The played catalogue, split into "has features" and "is missing features",
#: with the play-weighted gap. Counted in SQL so the number is the database's.
_GAP_SQL = text("""
    WITH played AS (
        SELECT track_id, COUNT(*) AS play_count
        FROM listening_history
        WHERE track_id IS NOT NULL
        GROUP BY track_id
    )
    SELECT
        (SELECT COUNT(*) FROM played) AS played_total,
        (SELECT COUNT(*) FROM played p
           JOIN track_features tf ON tf.track_id = p.track_id)
                                      AS played_with_features,
        (SELECT COUNT(*) FROM played p
          WHERE NOT EXISTS (
                SELECT 1 FROM track_features tf
                 WHERE tf.track_id = p.track_id))
                                      AS played_missing,
        (SELECT COALESCE(SUM(p.play_count), 0) FROM played p
          WHERE NOT EXISTS (
                SELECT 1 FROM track_features tf
                 WHERE tf.track_id = p.track_id))
                                      AS plays_missing,
        (SELECT COUNT(*) FROM listening_history) AS total_plays
""")

#: The work list: played tracks with no features, most-played first. Ordered by
#: play count so a bounded run spends its budget on the tracks that matter most.
_WORKLIST_SQL = text("""
    WITH plays AS (
        SELECT track_id, COUNT(*) AS play_count
        FROM listening_history
        WHERE track_id IS NOT NULL
        GROUP BY track_id
    )
    SELECT
        t.id,
        t.name AS track_name,
        t.spotify_uri,
        COALESCE(a.name, '(unknown)') AS artist_name,
        p.play_count
    FROM plays p
    JOIN tracks t ON t.id = p.track_id
    LEFT JOIN artists a ON a.id = t.artist_id
    LEFT JOIN track_features tf ON tf.track_id = t.id
    WHERE tf.track_id IS NULL
      AND p.play_count >= :min_plays
    ORDER BY p.play_count DESC, t.id
    LIMIT :limit
""")

#: ``DO NOTHING`` is what makes a re-run a no-op even if the work list were ever
#: wrong: an existing feature row is never overwritten, so the job only adds.
_UPSERT_SQL = text("""
    INSERT INTO track_features (
        track_id, danceability, energy, loudness, speechiness,
        acousticness, instrumentalness, liveness, valence, tempo,
        key, mode, time_signature, feature_vector
    )
    VALUES (
        :track_id, :danceability, :energy, :loudness, :speechiness,
        :acousticness, :instrumentalness, :liveness, :valence, :tempo,
        :key, :mode, :time_signature, CAST(:feature_vector AS vector(12))
    )
    ON CONFLICT (track_id) DO NOTHING
""")

#: Why a played track with no features could not be closed. Kept as an explicit
#: vocabulary so the per-run accounting is stable and greppable.
REASON_ENDPOINT_RESTRICTED = "endpoint_restricted"
REASON_UNAVAILABLE = "unavailable"
REASON_FETCH_ERROR = "fetch_error"
REASON_NO_SPOTIFY_URI = "no_spotify_uri"

ALL_REASONS: tuple[str, ...] = (
    REASON_ENDPOINT_RESTRICTED,
    REASON_UNAVAILABLE,
    REASON_FETCH_ERROR,
    REASON_NO_SPOTIFY_URI,
)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class AudioFeatureEndpointRestricted(Exception):
    """The Spotify audio-features endpoint refused the whole batch (e.g. 403).

    Raised by a fetcher when the refusal is not per-track but endpoint-wide, so
    the job can account for the batch as ``endpoint_restricted`` rather than
    blaming 100 individual tracks. Not fatal: the job skips the batch and the
    next run resumes.
    """


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------


@dataclass
class GapStats:
    """How much of the played catalogue actually has audio features."""

    played_total: int = 0
    played_with_features: int = 0
    played_missing: int = 0
    plays_missing: int = 0
    total_plays: int = 0

    @property
    def missing_pct_of_tracks(self) -> float:
        """Percentage of distinct played tracks that lack features."""
        if self.played_total <= 0:
            return 0.0
        return 100.0 * self.played_missing / self.played_total

    @property
    def missing_pct_of_plays(self) -> float:
        """Percentage of individual plays that lack features."""
        if self.total_plays <= 0:
            return 0.0
        return 100.0 * self.plays_missing / self.total_plays

    def as_dict(self) -> dict[str, Any]:
        """Serialise for the job result and ``learning_runs.details``."""
        return {
            "played_total": self.played_total,
            "played_with_features": self.played_with_features,
            "played_missing": self.played_missing,
            "plays_missing": self.plays_missing,
            "total_plays": self.total_plays,
            "missing_pct_of_tracks": round(self.missing_pct_of_tracks, 4),
            "missing_pct_of_plays": round(self.missing_pct_of_plays, 4),
        }


@dataclass
class BackfillResult:
    """The outcome of one gap-filler run, as written to ``learning_runs``."""

    status: str = "success"
    candidates: int = 0
    items_created: int = 0
    batches: int = 0
    errors: int = 0
    by_reason: dict[str, int] = field(default_factory=dict)
    duration_seconds: float = 0.0
    gap_before: dict[str, Any] = field(default_factory=dict)
    gap_after: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Serialise with the keys the scheduler/CLI already understand."""
        payload: dict[str, Any] = {
            "status": self.status,
            # ``run_job`` reads these two for the learning_runs counters.
            "items_processed": self.candidates,
            "items_created": self.items_created,
            "candidates": self.candidates,
            "batches": self.batches,
            "errors": self.errors,
            "by_reason": self.by_reason,
            "duration_seconds": round(self.duration_seconds, 3),
            "gap_before": self.gap_before,
            "gap_after": self.gap_after,
        }
        if self.error is not None:
            payload["error"] = self.error
        return payload


# ---------------------------------------------------------------------------
# Fetcher protocol + default implementation
# ---------------------------------------------------------------------------


class AudioFeatureFetcher(Protocol):
    """A producer of real audio-feature dicts for a batch of Spotify track ids."""

    async def fetch(self, track_ids: list[str]) -> dict[str, dict[str, Any] | None]:
        """Return ``{clean_track_id: features | None}`` for *track_ids*.

        A ``None`` value means the API knows of no features for that id (the
        track is unavailable in this market or has been removed). Raises
        :class:`AudioFeatureEndpointRestricted` when the endpoint refuses the
        batch as a whole.
        """
        ...


class SpotifyAudioFeatureFetcher:
    """The production fetcher: the Spotify Web API, one batch at a time.

    Delegates to :class:`AudioFeatureService` so the features land in exactly the
    shape the incremental enrichment path writes. The service is constructed on
    the first batch, never at import time. A 403 on the audio-features endpoint
    is turned into :class:`AudioFeatureEndpointRestricted` so the whole batch is
    accounted for as ``endpoint_restricted`` rather than as 100 dead tracks.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        spotify_token: str | None = None,
    ) -> None:
        self._settings = settings
        self._spotify_token = spotify_token
        self._service: Any = None

    def _ensure_service(self) -> Any:
        """Build the audio-feature service once, lazily."""
        if self._service is None:
            from spotify_ai.enrichment.audio_feature_service import (
                AudioFeatureService,
            )

            self._service = AudioFeatureService(settings=self._settings)
        return self._service

    def _token(self) -> str:
        """The Spotify bearer token, from the constructor or the environment."""
        if self._spotify_token:
            return self._spotify_token
        return os.environ.get("SPOTIFY_ACCESS_TOKEN", "")

    async def fetch(self, track_ids: list[str]) -> dict[str, dict[str, Any] | None]:
        """Fetch features for *track_ids*, raising on an endpoint-wide refusal."""
        if not track_ids:
            return {}
        token = self._token()
        if not token:
            # No credential is not a per-track problem: account for it as a
            # restricted endpoint so the run reports the real blocker.
            raise AudioFeatureEndpointRestricted(
                "no SPOTIFY_ACCESS_TOKEN available for the audio-features endpoint"
            )
        service = self._ensure_service()
        results = await service.fetch_audio_features_spotify(token, track_ids)
        # ``fetch_audio_features_spotify`` swallows a non-200 into all-None.
        # Distinguish "endpoint refused us" from "these tracks are unavailable"
        # by asking the API once more for a single id we can inspect.
        if results and all(value is None for value in results.values()):
            status = await self._probe_status(token, track_ids[0])
            if status is not None and status >= 400:
                raise AudioFeatureEndpointRestricted(
                    f"Spotify /audio-features returned HTTP {status} for this app"
                )
        return results

    async def aclose(self) -> None:
        """Close the underlying HTTP client if one was created."""
        if self._service is not None:
            client = getattr(self._service, "_http_client", None)
            if client is not None and not getattr(client, "is_closed", True):
                await client.aclose()

    async def _probe_status(self, token: str, track_id: str) -> int | None:
        """Return the raw HTTP status for one audio-features request, or None."""
        service = self._ensure_service()
        try:
            client = await service._ensure_http_client()
            response = await client.get(
                "https://api.spotify.com/v1/audio-features",
                params={"ids": service._clean_track_id(track_id)},
                headers={"Authorization": f"Bearer {token}"},
            )
            return int(response.status_code)
        except Exception:  # noqa: BLE001 — a probe must never mask the fetch
            return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _chunks(items: list[dict[str, Any]], size: int) -> Iterator[list[dict[str, Any]]]:
    """Yield *items* in slices of at most *size*."""
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _vector_literal(vector: list[float]) -> str:
    """Render a float vector as the pgvector text literal."""
    return "[" + ",".join(repr(float(value)) for value in vector) + "]"


def _clean_track_id(spotify_uri: str | None) -> str | None:
    """Return the raw 22-char id from a canonical ``spotify:track:`` URI.

    Returns ``None`` for absent, local-file and non-track URIs, which can never
    be fetched from the Spotify catalogue.
    """
    if not spotify_uri:
        return None
    raw = spotify_uri.strip()
    if not raw.startswith("spotify:track:"):
        return None
    track_id = raw.split("spotify:track:", 1)[1]
    return track_id or None


def _env_int(name: str, default: int) -> int:
    """Read an integer override from the environment, ignoring bad input."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("Ignoring non-integer %s=%r", name, raw)
        return default


def _write_learning_run(result: dict[str, Any]) -> None:
    """Record one run in ``learning_runs`` with its per-reason breakdown.

    Best-effort on purpose — auditing must never turn a good run into a failure —
    but the details carry the whole result so the number is retrievable.
    """
    try:
        from spotify_ai.db.models import LearningRun
        from spotify_ai.db.session import sync_session_factory

        now = datetime.now(UTC)
        with sync_session_factory() as db:
            db.add(
                LearningRun(
                    kind="audio_feature.backfill",
                    status=str(result.get("status", "success")),
                    started_at=now,
                    finished_at=now,
                    items_processed=int(result.get("items_processed", 0)),
                    items_created=int(result.get("items_created", 0)),
                    details=result,
                )
            )
            db.commit()
    except Exception:  # noqa: BLE001 — auditing must never break the job
        logger.warning("Could not record learning run for audio_feature.backfill")


# ---------------------------------------------------------------------------
# The job
# ---------------------------------------------------------------------------


class AudioFeatureGapJob:
    """Close the played-catalogue audio-feature gap in bounded batches (C-15).

    Usage::

        async with async_session_factory() as session:
            result = await AudioFeatureGapJob().run(session)

    ``limit=0`` (or ``AUDIO_FEATURE_BACKFILL_LIMIT=0``) measures the gap and
    writes nothing — the cheap way for an operator to read the current number.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        fetcher: AudioFeatureFetcher | None = None,
        batch_size: int | None = None,
        limit: int | None = None,
        min_plays: int | None = None,
        recorder: Any = None,
    ) -> None:
        self._settings = settings or Settings()
        self._fetcher = fetcher
        self._batch_size = max(
            1,
            min(
                SPOTIFY_MAX_IDS_PER_REQUEST,
                batch_size
                if batch_size is not None
                else _env_int(_ENV_BATCH_SIZE, DEFAULT_BATCH_SIZE),
            ),
        )
        self._limit = max(
            0,
            limit if limit is not None else _env_int(_ENV_LIMIT, DEFAULT_RUN_LIMIT),
        )
        self._min_plays = (
            int(min_plays)
            if min_plays is not None
            else int(self._settings.enrichment_min_plays)
        )
        self._recorder = recorder or _write_learning_run

    # ── Public API ──────────────────────────────────────────────────────────

    async def measure_gap(self, session: AsyncSession) -> GapStats:
        """Count the played-catalogue audio-feature gap from the database."""
        result = await session.execute(_GAP_SQL)
        row = result.mappings().one()
        return GapStats(
            played_total=int(row["played_total"] or 0),
            played_with_features=int(row["played_with_features"] or 0),
            played_missing=int(row["played_missing"] or 0),
            plays_missing=int(row["plays_missing"] or 0),
            total_plays=int(row["total_plays"] or 0),
        )

    async def run(self, session: AsyncSession) -> dict[str, Any]:
        """Close one bounded slice of the gap; return the run result.

        A failure mid-loop is reported as ``status="error"`` with whatever was
        already committed left in place, so the next run resumes.
        """
        started = time.monotonic()
        before = await self.measure_gap(session)

        candidates = (
            await self._fetch_pending(session, self._limit) if self._limit > 0 else []
        )

        created = 0
        batches = 0
        errors = 0
        by_reason: dict[str, int] = {reason: 0 for reason in ALL_REASONS}
        failure: str | None = None

        if candidates:
            fetcher = self._fetcher or SpotifyAudioFeatureFetcher(
                settings=self._settings
            )
            try:
                for chunk in _chunks(candidates, self._batch_size):
                    created += await self._process_chunk(
                        session, fetcher, chunk, by_reason
                    )
                    # Commit once per batch: a crash loses at most this batch,
                    # and only what the commit accepted is counted as created.
                    await session.commit()
                    batches += 1
            except Exception as exc:  # noqa: BLE001 — reported, then resumed next run
                logger.exception(
                    "Audio-feature backfill failed after %d batches", batches
                )
                failure = f"{type(exc).__name__}: {exc}"[:500]

        errors = sum(by_reason.values())
        after = await self._measure_after_failure(session, before)
        status = "error" if failure else ("partial" if errors else "success")
        result = BackfillResult(
            status=status,
            candidates=len(candidates),
            items_created=created,
            batches=batches,
            errors=errors,
            by_reason={k: v for k, v in by_reason.items() if v},
            duration_seconds=time.monotonic() - started,
            gap_before=before.as_dict(),
            gap_after=after.as_dict(),
            error=failure,
        )
        payload = result.as_dict()
        if created:
            # I-10: track_features gained rows, and a cached reader can select
            # them.  Placed after the payload is built so the run's own numbers
            # are unaffected; guarded so an empty run clears nothing (A-13).
            invalidate_on_write("enrichment.audio_features")
        self._recorder(payload)
        return payload

    # ── Internals ───────────────────────────────────────────────────────────

    async def _fetch_pending(
        self, session: AsyncSession, limit: int
    ) -> list[dict[str, Any]]:
        """Played tracks with no features, most-played first, capped at *limit*."""
        result = await session.execute(
            _WORKLIST_SQL, {"limit": limit, "min_plays": self._min_plays}
        )
        return [dict(row._mapping) for row in result.fetchall()]

    async def _process_chunk(
        self,
        session: AsyncSession,
        fetcher: AudioFeatureFetcher,
        chunk: list[dict[str, Any]],
        by_reason: dict[str, int],
    ) -> int:
        """Fetch and persist one chunk; return the rows genuinely created.

        Failures are counted into *by_reason* and never raised: a batch the
        endpoint refuses, a transport error, a track the API reports as
        unavailable, and a malformed URI are all skipped and reported.
        """
        fetchable: list[tuple[str, dict[str, Any]]] = []
        for track in chunk:
            clean_id = _clean_track_id(track.get("spotify_uri"))
            if clean_id is None:
                by_reason[REASON_NO_SPOTIFY_URI] += 1
            else:
                fetchable.append((clean_id, track))
        if not fetchable:
            return 0

        id_by_track: dict[str, dict[str, Any]] = dict(fetchable)
        try:
            features_by_id = await fetcher.fetch(list(id_by_track))
        except AudioFeatureEndpointRestricted:
            logger.warning(
                "Audio-features endpoint refused a batch of %d — skipping",
                len(fetchable),
            )
            by_reason[REASON_ENDPOINT_RESTRICTED] += len(fetchable)
            return 0
        except Exception:
            logger.exception("Audio-feature fetch failed (%d tracks)", len(fetchable))
            by_reason[REASON_FETCH_ERROR] += len(fetchable)
            return 0

        created = 0
        for track_id, track in id_by_track.items():
            features = features_by_id.get(track_id)
            if not features:
                by_reason[REASON_UNAVAILABLE] += 1
                continue
            created += await self._upsert(session, track["id"], features)
        return created

    async def _upsert(
        self, session: AsyncSession, track_id: int, features: dict[str, Any]
    ) -> int:
        """Insert features if absent; return 1 when a row was created."""
        vector = normalize_12d_vector(features)
        result = await session.execute(
            _UPSERT_SQL,
            {
                "track_id": int(track_id),
                "danceability": safe_float(features.get("danceability"), 0.5),
                "energy": safe_float(features.get("energy"), 0.5),
                "loudness": safe_float(features.get("loudness"), -10.0),
                "speechiness": safe_float(features.get("speechiness"), 0.05),
                "acousticness": safe_float(features.get("acousticness"), 0.5),
                "instrumentalness": safe_float(features.get("instrumentalness"), 0.0),
                "liveness": safe_float(features.get("liveness"), 0.1),
                "valence": safe_float(features.get("valence"), 0.5),
                "tempo": safe_float(features.get("tempo"), 120.0),
                "key": safe_str(features.get("key"), "0"),
                "mode": safe_str(features.get("mode"), "1"),
                "time_signature": safe_str(features.get("time_signature"), "4"),
                "feature_vector": _vector_literal(vector),
            },
        )
        return int(getattr(result, "rowcount", 0) or 0)

    async def _measure_after_failure(
        self, session: AsyncSession, before: GapStats
    ) -> GapStats:
        """Re-measure the gap, falling back to ``before`` if the DB is upset."""
        try:
            return await self.measure_gap(session)
        except Exception:  # noqa: BLE001 — never mask the real failure
            logger.warning("Could not re-measure the gap after the run")
            return before


# ---------------------------------------------------------------------------
# Convenience: a one-shot measurement over a sync connection
# ---------------------------------------------------------------------------


def measure_gap_sync() -> GapStats:
    """Count the gap over the synchronous engine (for the measurement script)."""
    from spotify_ai.db.session import sync_engine

    with sync_engine.connect() as conn:
        row = conn.execute(_GAP_SQL).mappings().one()
    return GapStats(
        played_total=int(row["played_total"] or 0),
        played_with_features=int(row["played_with_features"] or 0),
        played_missing=int(row["played_missing"] or 0),
        plays_missing=int(row["plays_missing"] or 0),
        total_plays=int(row["total_plays"] or 0),
    )


async def _run_cli(limit: int | None, batch_size: int | None, execute: bool) -> None:
    """Run the job over the async engine and print the result (CLI helper)."""
    from spotify_ai.db.session import async_session_factory

    kwargs: dict[str, Any] = {}
    if limit is not None:
        kwargs["limit"] = limit
    if batch_size is not None:
        kwargs["batch_size"] = batch_size
    job = AudioFeatureGapJob(**kwargs)
    async with async_session_factory() as session:
        if not execute:
            stats = await job.measure_gap(session)
            print("dry run — measured gap only:")
            for key, value in stats.as_dict().items():
                print(f"  {key}: {value}")
            return
        result = await job.run(session)
        print("run result:")
        for key, value in result.items():
            print(f"  {key}: {value}")


def main() -> None:
    """Entry point mirroring the other backfill scripts."""
    import argparse

    parser = argparse.ArgumentParser(description="Close the audio-feature gap (C-15)")
    parser.add_argument("--execute", action="store_true", help="write (default: dry)")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--batch-size", type=int, default=None)
    args = parser.parse_args()
    asyncio.run(_run_cli(args.limit, args.batch_size, args.execute))


if __name__ == "__main__":
    main()
