"""The enrichment pass ledger — one ``enrichment_jobs`` row per pass (roadmap G-6).

v2's ``P2-7`` left the question open: the empty ``enrichment_jobs`` table either
becomes the ledger of enrichment passes or it is dropped.  It becomes the ledger,
and this module is the writer it never had — before this, only the asynchronous
web trigger (``POST /api/enrich``) touched the table, so every pass started from
the CLI (``spotify-ai enrich``), from the in-process timer
(:class:`~spotify_ai.services.background_scheduler.BackgroundScheduler`) or from
the learning loop (:meth:`LearningScheduler._job_enrich`) left no row at all.

**Every enrichment trigger funnels through** :meth:`EnrichmentPipeline.run_all`,
so that is where the pass is timed and accounted — one choke point, one row per
pass, whichever door the pass came through.

What a row records (``enrichment_jobs`` columns, with the accounting in
``result``):

* ``status`` — the pass's :data:`VERDICTS` word, translated for the polling
  contract (``ok`` is stored as ``completed``: ``GET /api/enrich/status/{id}``
  already answered in those terms).
* ``result`` — ``rows_in``/``rows_out`` (the ledger's own counts, see
  :func:`counts_from_result`), the per-pass breakdown behind them, ``cost_usd``
  with its ``cost_source``, ``duration_seconds`` and the ``verdict``.
* ``error`` — the exception that ended a failed pass, so an errored run is
  readable on the page without opening the logs.

Two honesty rules, because a ledger whose numbers are invented is worse than no
ledger:

* **Cost is the process's LLM meter, not an invoice.**  :func:`llm_cost_usd`
  reads the app's existing ``global_telemetry`` estimate (list prices, and the
  embedder's token counts are already ``estimated``), so the delta across a pass
  is what that meter saw while the pass ran; ``cost_source`` says so, and a
  concurrent chat request that spends mid-pass lands in the same delta.  It is
  never a number nobody measured.
* **A no-op pass is not a failure.**  A pass that found nothing to do is
  ``ok`` with ``rows_out = 0``; only errors, or errors that consumed the whole
  pass, make a row ``partial``/``failed`` (:func:`verdict_for`).
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Any, Callable

logger = logging.getLogger(__name__)

#: The three words the ledger uses for a pass.  The page renders them; the
#: polling endpoints keep reading ``status``, which is the same word translated
#: (see :data:`STATUS_FOR_VERDICT`).
VERDICT_OK = "ok"
VERDICT_PARTIAL = "partial"
VERDICT_FAILED = "failed"

VERDICTS: tuple[str, ...] = (VERDICT_OK, VERDICT_PARTIAL, VERDICT_FAILED)

#: ``verdict`` → the ``enrichment_jobs.status`` value stored for it.  ``ok`` is
#: ``completed`` because that is the word the pre-existing
#: ``GET /api/enrich/status/{job_id}`` response has always used; changing it
#: would break a caller over a synonym.
STATUS_FOR_VERDICT: dict[str, str] = {
    VERDICT_OK: "completed",
    VERDICT_PARTIAL: "partial",
    VERDICT_FAILED: "failed",
}

#: Where the cost figure came from.  Only one source exists today; naming it on
#: every row is what keeps a future provider-reported number distinguishable
#: from this estimate.
COST_SOURCE = "telemetry-delta"


def llm_cost_usd() -> float:
    """The process's LLM cost meter, in USD, or ``0.0`` if it cannot be read.

    Deliberately total: the meter is an estimate for the ledger's accounting,
    and a ledger write must never fail because the meter was missing.
    """
    try:
        from spotify_ai.analytics.telemetry import global_telemetry

        return float(global_telemetry.llm.estimated_cost_usd)
    except Exception:  # noqa: BLE001 — accounting, not the pass
        return 0.0


def verdict_for(*, error: str | None, errors: int, rows_out: int) -> str:
    """The verdict one pass earned.

    ``error`` is a fatal exception (the pass raised); ``errors`` is the number of
    per-track failures the pass counted; ``rows_out`` is what it managed to
    write anyway.  A pass that raised is ``failed``; a pass with per-track
    failures that still wrote something is ``partial``; a pass whose only
    outcome was errors is ``failed``; everything else — including a pass with
    nothing to do — is ``ok``.
    """
    if error:
        return VERDICT_FAILED
    if errors <= 0:
        return VERDICT_OK
    return VERDICT_PARTIAL if rows_out > 0 else VERDICT_FAILED


@dataclass
class PassCounts:
    """Rows in, rows out, and the per-pass breakdown behind them."""

    rows_in: int = 0
    rows_out: int = 0
    breakdown: dict[str, int] = field(default_factory=dict)


def counts_from_result(result: Any) -> PassCounts:
    """Read the ledger's counts off an :class:`EnrichmentResult` (or a double).

    ``rows_in`` is the number of tracks the pass looked at: the text work list
    plus each later work list the run reports (``vibe_tracks_seen``,
    ``audio_tracks_seen``).  ``rows_out`` is the number of rows the pass wrote or
    updated, summed over its sub-passes — a track enriched in both lyrics and
    vibe counts once for each write it caused, because the ledger counts work
    items, not distinct tracks.  Both are read with ``getattr`` defaults so a
    result object from another caller still records something true.
    """
    text = _count(result, "tracks_processed")
    vibe_in = _count(result, "vibe_tracks_seen")
    audio_in = _count(result, "audio_tracks_seen")
    lyrics = _count(result, "lyrics_enriched")
    cultural = _count(result, "cultural_enriched")
    vibe_out = _count(result, "vibe_enriched")
    audio_out = _count(result, "audio_enriched")
    stats = _count(result, "tracks_stats_updated")
    references = _count(result, "scraper_references_stored")
    return PassCounts(
        rows_in=text + vibe_in + audio_in,
        rows_out=lyrics + cultural + vibe_out + audio_out + stats + references,
        breakdown={
            "tracks_processed": text,
            "vibe_tracks_seen": vibe_in,
            "audio_tracks_seen": audio_in,
            "lyrics_enriched": lyrics,
            "cultural_enriched": cultural,
            "vibe_enriched": vibe_out,
            "audio_enriched": audio_out,
            "tracks_stats_updated": stats,
            "scraper_references_stored": references,
        },
    )


def _count(result: Any, name: str) -> int:
    """One counter off *result*, as an int, defaulting to ``0``."""
    try:
        return int(getattr(result, name, 0) or 0)
    except TypeError, ValueError:  # a double may answer with something odd
        return 0


class PassLedger:
    """One enrichment pass, timed and accounted, written to ``enrichment_jobs``.

    The ledger is started by :meth:`EnrichmentPipeline.run_all` before the
    passes run and written once at the end — ``finished`` for a pass that
    returned, ``failed`` for one that raised.  Writing is best-effort: the write
    goes through the pass's own session, and a ledger that cannot be written
    logs a warning rather than turning a good pass into a failure.
    """

    def __init__(
        self,
        *,
        mode: str,
        limit: int,
        job_id: str | None = None,
        cost_meter: Callable[[], float] | None = None,
        clock: Callable[[], datetime] | None = None,
        timer: Callable[[], float] | None = None,
    ) -> None:
        """Start the clock on one pass.

        Args:
            mode: the pipeline mode (``all`` | ``lyrics`` | …), recorded as the
                job's name.
            limit: the pass's own limit, recorded so the row explains its size.
            job_id: the ``enrichment_jobs`` row this pass *is*.  ``POST
                /api/enrich`` creates the row before the pass starts so the
                caller can poll it; passing its id updates that row instead of
                leaving a second one behind.  ``None`` means the ledger creates
                the row.
            cost_meter: the USD meter to difference across the pass (tests
                inject one; the default is :func:`llm_cost_usd`).
            clock: wall clock, for the row's timestamps.
            timer: monotonic clock, for the duration.
        """
        self.mode = mode
        self.limit = limit
        self.job_id = job_id
        self.started_at = (clock or _utcnow)()
        self._timer = timer or monotonic
        self._cost_meter = cost_meter or llm_cost_usd
        self._started_monotonic = self._timer()
        self._cost_before = self._cost_meter()

    @property
    def duration_seconds(self) -> float:
        """How long the pass has been running, in seconds."""
        return max(0.0, self._timer() - self._started_monotonic)

    @property
    def cost_usd(self) -> float:
        """What the LLM meter moved while the pass ran, in USD."""
        return max(0.0, self._cost_meter() - self._cost_before)

    def record_payload(
        self,
        *,
        result: Any = None,
        error: str | None = None,
        verdict: str | None = None,
    ) -> dict[str, Any]:
        """The ``result`` JSONB this pass is recorded with.

        Carries the pipeline's existing counters — ``GET
        /api/enrich/status/{job_id}`` and ``GET /api/enrich/history`` read them —
        alongside G-6's accounting, so the row answers both questions.
        """
        counts = counts_from_result(result) if result is not None else PassCounts()
        errors = _count(result, "errors") if result is not None else _count_error(error)
        word = verdict or verdict_for(
            error=error, errors=errors, rows_out=counts.rows_out
        )
        payload: dict[str, Any] = {
            # The pipeline's own counters, kept for the polling contract.
            "status": word,
            "tracks_processed": _count(result, "tracks_processed"),
            "lyrics_enriched": _count(result, "lyrics_enriched"),
            "cultural_enriched": _count(result, "cultural_enriched"),
            "vibe_enriched": _count(result, "vibe_enriched"),
            "audio_enriched": _count(result, "audio_enriched"),
            "vibe_tracks_seen": _count(result, "vibe_tracks_seen"),
            "audio_tracks_seen": _count(result, "audio_tracks_seen"),
            "tracks_stats_updated": _count(result, "tracks_stats_updated"),
            "scraper_references_stored": _count(result, "scraper_references_stored"),
            "errors": errors,
            # G-6's accounting.
            "verdict": word,
            "rows_in": counts.rows_in,
            "rows_out": counts.rows_out,
            "counts": counts.breakdown,
            "cost_usd": round(self.cost_usd, 6),
            "cost_source": COST_SOURCE,
            "duration_seconds": round(self.duration_seconds, 3),
            "mode": self.mode,
            "limit": self.limit,
        }
        if error:
            payload["error"] = error
        return payload

    async def record(
        self,
        session: Any,
        *,
        result: Any = None,
        error: str | None = None,
        verdict: str | None = None,
    ) -> bool:
        """Write the pass's row through *session*.  ``True`` when it landed.

        The row is committed here rather than left for the caller: two of the
        four triggers (the CLI and the in-process timer) close their session
        without committing, and a ledger row that only exists when the caller
        happens to commit is not a ledger.
        """
        try:
            from spotify_ai.db.models import EnrichmentJob

            payload = self.record_payload(result=result, error=error, verdict=verdict)
            job = None
            if self.job_id:
                job = await session.get(EnrichmentJob, self.job_id)
            if job is None:
                job = EnrichmentJob(
                    job_id=self.job_id or str(uuid.uuid4()),
                    mode=self.mode,
                    limit_tracks=self.limit,
                )
                session.add(job)
            job.status = STATUS_FOR_VERDICT.get(payload["verdict"], payload["verdict"])
            job.result = payload
            job.error = error[:500] if error else None
            job.started_at = self.started_at
            job.completed_at = _utcnow()
            await session.commit()
            return True
        except Exception as exc:  # noqa: BLE001 — the pass stands, the row may not
            logger.warning("Could not record the enrichment pass ledger row (%s)", exc)
            return False

    async def finished(self, session: Any, result: Any) -> bool:
        """Record a pass that returned a result."""
        return await self.record(session, result=result)

    async def failed(self, session: Any, exc: BaseException) -> bool:
        """Record a pass that raised, after making the session usable again.

        A statement that raised leaves the session refusing every later one, so
        the failure is recorded on a rolled-back session — the pass is over
        either way, and an errored run that leaves no row is exactly what the
        page exists to prevent.
        """
        try:
            await session.rollback()
        except Exception:  # noqa: BLE001 — recording below is what matters
            logger.debug("Could not roll back the pass session before recording")
        detail = f"{type(exc).__name__}: {exc}"[:500]
        return await self.record(session, error=detail, verdict=VERDICT_FAILED)


def _count_error(error: str | None) -> int:
    """A failed pass counts as at least one error, so its verdict is ``failed``."""
    return 1 if error else 0


def _utcnow() -> datetime:
    """Aware UTC now — the column is ``timestamptz``."""
    return datetime.now(UTC)
