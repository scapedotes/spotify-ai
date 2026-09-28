"""Background enrichment scheduler — periodically runs the pipeline for new tracks.

Provides an asyncio-based scheduler that triggers enrichment pipeline runs
at configurable intervals.  Designed for lightweight deployments; for
production, replace with APScheduler, cron, or a dedicated task queue.

Usage::

    scheduler = BackgroundScheduler()
    await scheduler.start()
    # ... app runs ...
    status = scheduler.status()  # {"running": True, "last_run": ..., ...}
    await scheduler.stop()
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime


from spotify_ai.config.settings import Settings
from spotify_ai.db.session import async_session_factory
from spotify_ai.enrichment.pipeline import EnrichmentPipeline, EnrichmentResult

logger = logging.getLogger(__name__)


class BackgroundScheduler:
    """Periodically runs the enrichment pipeline for newly imported tracks.

    Uses an asyncio task with ``asyncio.sleep()``; no external dependency.
    The pipeline is called with the configured mode and limit; errors in a
    single run are logged but never kill the scheduler loop.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        """Initialise the scheduler.

        Args:
            settings: App settings.  Defaults to ``Settings()`` if omitted.
        """
        self._settings = settings or Settings()
        self._interval = max(
            60, self._settings.enrichment_scheduler_interval_minutes * 60
        )
        self._mode = self._settings.enrichment_scheduler_mode
        self._limit = self._settings.enrichment_scheduler_limit
        self._enabled = self._settings.enrichment_scheduler_enabled

        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._last_run: datetime | None = None
        self._last_result: EnrichmentResult | None = None
        self._last_error: str | None = None
        self._last_brake: str | None = None
        self._run_count: int = 0
        self._next_run: datetime | None = None

    # ── Public API ──────────────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        """Whether the scheduler is configured to run."""
        return self._enabled

    async def start(self) -> None:
        """Start the background scheduler loop.

        No-op if the scheduler is not enabled or already running.
        """
        if not self._enabled:
            logger.info("Background scheduler is disabled — skipping start.")
            return
        if self._running:
            logger.warning("Background scheduler is already running.")
            return

        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info(
            "Background scheduler started — interval=%ds mode=%s limit=%d",
            self._interval,
            self._mode,
            self._limit,
        )

    async def stop(self) -> None:
        """Stop the background scheduler loop gracefully."""
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info(
            "Background scheduler stopped — %d runs completed.", self._run_count
        )

    def status(self) -> dict[str, object]:
        """Return the scheduler's current status as a dict."""
        return {
            "enabled": self._enabled,
            "running": self._running,
            "interval_seconds": self._interval,
            "mode": self._mode,
            "limit": self._limit,
            "run_count": self._run_count,
            "last_run": self._last_run.isoformat() if self._last_run else None,
            "next_run": self._next_run.isoformat() if self._next_run else None,
            "last_error": self._last_error,
            #: Set when the cost brake (roadmap H-8) skipped the last tick: the
            #: run did not happen, and the operator has to be able to see why
            #: without reading the log.
            "last_brake": self._last_brake,
            "last_result": {
                "tracks_processed": self._last_result.tracks_processed
                if self._last_result
                else 0,
                "vibe_enriched": self._last_result.vibe_enriched
                if self._last_result
                else 0,
                "lyrics_enriched": self._last_result.lyrics_enriched
                if self._last_result
                else 0,
                "audio_enriched": self._last_result.audio_enriched
                if self._last_result
                else 0,
                "errors": self._last_result.errors if self._last_result else 0,
            },
        }

    # ── Internal ────────────────────────────────────────────────────────────

    async def _loop(self) -> None:
        """Main scheduler loop — sleeps then runs, forever, until stopped."""
        while self._running:
            self._next_run = datetime.now(UTC) + datetime.timedelta(
                seconds=self._interval
            )
            await asyncio.sleep(self._interval)
            if not self._running:
                break
            await self._run_once()

    def _brake_decision(self) -> dict[str, object]:
        """Ask the cost guardrail whether this tick may spend (roadmap H-8)."""
        from spotify_ai.services.cost_guardrails import CostGuardrails

        return CostGuardrails(settings=self._settings).guard("enrich")

    async def _run_once(self) -> None:
        """Execute a single enrichment pipeline run."""
        self._last_run = datetime.now(UTC)
        self._run_count += 1
        self._last_error = None

        decision = await asyncio.to_thread(self._brake_decision)
        if not decision["allowed"]:
            # The cost brake has closed the month (roadmap H-8).  The pipeline
            # buys LLM tokens per track, so this loop is exactly the spend to
            # stop; a skip is not an error, so ``_last_error`` stays None and
            # the reason goes to the log and to ``last_brake``.
            self._last_brake = str(decision["reason"])
            logger.warning(
                "Scheduled enrichment run #%d skipped by the cost brake: %s",
                self._run_count,
                decision["reason"],
            )
            return
        self._last_brake = None

        try:
            async with async_session_factory() as session:
                pipeline = EnrichmentPipeline(settings=self._settings)
                result = await pipeline.run_all(
                    session=session,
                    mode=self._mode,
                    limit=self._limit,
                )
                self._last_result = result
                logger.info(
                    "Scheduled enrichment run #%d complete — %d tracks, %d vibe, %d lyrics, %d errors",
                    self._run_count,
                    result.tracks_processed,
                    result.vibe_enriched,
                    result.lyrics_enriched,
                    result.errors,
                )
        except Exception:
            logger.exception("Scheduled enrichment run #%d failed", self._run_count)
            self._last_error = f"Enrichment run #{self._run_count} failed — see logs"
            self._last_result = None
