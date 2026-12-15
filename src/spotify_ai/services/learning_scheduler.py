"""The continuous learning loop.

Five independent jobs run on their own timers, each recording a ``learning_runs``
row so the UI (and the operator) can see what the system has actually learned and
when:

* ``ingest``      — recently-played, liked songs, library, artist genres
* ``enrich``      — lyrics, sentiment, vibe vectors for tracks that lack them
* ``taste``       — recompute the taste model from all evidence streams
* ``snapshots``   — roll the current period into a snapshot and score drift
* ``insights``    — refresh the proactive digest (new artists, drift, milestones)
* ``cost``        — check the month's spend and fire the budget alerts (roadmap H-8)

Design notes: every job runs in a worker thread against a sync session, so a slow
Spotify page or a big aggregate never blocks the event loop; a failing job is
recorded as an error and retried on its next tick rather than killing the loop.
``cost`` is the exception that proves the rule about rows: it records one
``learning_runs`` row per threshold it fires (``kind='cost.alert'``) rather than
one row per execution, and it is the only job whose *absence* of work is the
desired outcome.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Callable

from spotify_ai.config.settings import Settings
from spotify_ai.services.cost_guardrails import SPENDING_JOBS

logger = logging.getLogger(__name__)


def _seconds_between(started: datetime, finished: datetime) -> float:
    """The whole seconds between two moments, never negative.

    A clock that steps backwards between the two readings (NTP, a test's fake
    clock) must not put a negative duration on a ledger row: the page would
    render it as if the job had finished before it began.
    """
    return round(max(0.0, (finished - started).total_seconds()), 3)


#: How long the loop waits before its first tick (J-4).  Every job is "due" at
#: boot because ``last_run`` is per-process, so without a grace the ingest starts
#: fetching the whole library the moment the process comes up — competing with
#: startup for the database and the network, and with a second instance for the
#: Spotify account.  The app binds and serves during this window; the jobs then
#: run as usual.
STARTUP_GRACE_SECONDS: float = 20.0


class LearningScheduler:
    """Run the ingest, enrich, taste, snapshot and insight jobs on timers."""

    JOB_INTERVALS: dict[str, timedelta] = {}

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        startup_grace_seconds: float | None = None,
    ) -> None:
        """Configure the loop from settings.

        Args:
            settings: App settings (defaults to ``Settings()``).
            startup_grace_seconds: Override the first-tick delay; ``0`` runs the
                first tick immediately, which is what the tests want.
        """
        self._settings = settings or Settings()
        self._tick = max(30, int(self._settings.learning_tick_seconds))
        self._enabled = bool(self._settings.learning_scheduler_enabled)
        self._grace = (
            STARTUP_GRACE_SECONDS
            if startup_grace_seconds is None
            else max(0.0, float(startup_grace_seconds))
        )
        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._last_tick: datetime | None = None
        #: Counted by the loop, but initialised here: ``stop()`` logs it, and a
        #: disabled scheduler is stopped without the loop ever having run.
        self._tick_count = 0
        self._jobs: dict[str, dict[str, Any]] = {
            "ingest": {
                "interval": timedelta(
                    seconds=max(
                        300, int(self._settings.learning_ingest_interval_seconds)
                    )
                ),
                "last_run": None,
                "last_status": None,
                "last_error": None,
                "runs": 0,
            },
            "enrich": {
                "interval": timedelta(
                    minutes=max(
                        30, int(self._settings.learning_enrich_interval_minutes)
                    )
                ),
                "last_run": None,
                "last_status": None,
                "last_error": None,
                "runs": 0,
            },
            "taste": {
                "interval": timedelta(
                    minutes=max(60, int(self._settings.learning_taste_interval_minutes))
                ),
                "last_run": None,
                "last_status": None,
                "last_error": None,
                "runs": 0,
            },
            "snapshots": {
                "interval": timedelta(
                    minutes=max(
                        360, int(self._settings.learning_snapshot_interval_minutes)
                    )
                ),
                "last_run": None,
                "last_status": None,
                "last_error": None,
                "runs": 0,
            },
            "memory-synthesis": {
                "interval": timedelta(hours=24),
                "last_run": None,
                "last_status": None,
                "last_error": None,
                "runs": 0,
            },
        }

    # ── Public API ──────────────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        """Whether the loop is configured to run."""
        return self._enabled

    async def start(self) -> None:
        """Start the loop unless it is disabled or already running."""
        if not self._enabled:
            logger.info(
                "Learning scheduler disabled — set LEARNING_SCHEDULER_ENABLED=true"
            )
            return
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())
        logger.info("Learning scheduler started (tick %ds)", self._tick)

    async def stop(self) -> None:
        """Stop the loop and wait for the current tick to finish."""
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("Learning scheduler stopped after %d ticks", self._tick_count)

    def status(self) -> dict[str, Any]:
        """Return the loop's state and its per-job bookkeeping."""
        return {
            "enabled": self._enabled,
            "running": self._running,
            "tick_seconds": self._tick,
            "ticks": self._tick_count,
            "last_tick": self._last_tick.isoformat() if self._last_tick else None,
            "jobs": {
                name: {
                    "interval_seconds": int(state["interval"].total_seconds()),
                    "last_run": state["last_run"].isoformat()
                    if state["last_run"]
                    else None,
                    "last_status": state["last_status"],
                    "last_error": state["last_error"],
                    "runs": state["runs"],
                }
                for name, state in self._jobs.items()
            },
        }

    async def run_job(self, name: str) -> dict[str, Any]:
        """Run one job now, regardless of its timer.

        The two jobs that buy LLM tokens (``enrich``, ``vibe-backfill``) are
        gated by the cost brake first (roadmap H-8): once the month's spend has
        reached the budget they return ``status="skipped"`` instead of starting,
        which the CLI reports without failing the execution — a brake is not an
        error, and a Cloud Run Job that exits non-zero here would fire the
        failure alert instead of the cost one.
        """
        handlers: dict[str, Callable[[], Any]] = {
            "ingest": self._job_ingest,
            "enrich": self._job_enrich,
            "taste": self._job_taste,
            "snapshots": self._job_snapshots,
            "vibe-backfill": self._job_vibe_backfill,
            "digest": self._job_digest,
            "discover": self._job_discover,
            "drift-notify": self._job_drift_notify,
            "cost": self._job_cost,
            "memory-rebuild": self._job_memory_rebuild,
            "memory-synthesis": self._job_memory_synthesis,
            "archive": self._job_archive,
        }
        handler = handlers.get(name)
        if handler is None:
            raise ValueError(f"Unknown learning job: {name!r}")
        if name in SPENDING_JOBS:
            decision = await asyncio.to_thread(self._brake_decision, name)
            if not decision["allowed"]:
                return {
                    "status": "skipped",
                    "job": name,
                    "items_processed": 0,
                    "reason": decision["reason"],
                    "brake": decision,
                }
        return await handler()

    def _brake_decision(self, job: str) -> dict[str, Any]:
        """Ask the cost guardrail whether *job* may spend this month (H-8)."""
        from spotify_ai.services.cost_guardrails import CostGuardrails

        return CostGuardrails(settings=self._settings).guard(job)

    # ── Loop ────────────────────────────────────────────────────────────────

    async def _loop(self) -> None:
        """Tick forever: run every job whose interval has elapsed.

        The first tick waits out :data:`STARTUP_GRACE_SECONDS` before running
        anything (J-4).  ``last_run`` is per-process state, so at boot *every* job
        is "due" at once: ingest would start fetching the whole Spotify library and
        every playlist the moment the process came up, competing with the rest of
        startup for the database and the network.  Measured on this host, that is
        how a second instance came to sit in startup for nine minutes while its
        sibling ingested, and how requests during a sync returned 500s.  The grace
        lets the app bind and serve first; the jobs still run, a few seconds later.
        """
        self._tick_count = 0
        if self._grace:
            await asyncio.sleep(self._grace)
        while self._running:
            self._last_tick = datetime.now(UTC)
            self._tick_count += 1
            for name in list(self._jobs):
                state = self._jobs[name]
                last = state["last_run"]
                if last is None or datetime.now(UTC) - last >= state["interval"]:
                    try:
                        await self.run_job(name)
                    except Exception:  # noqa: BLE001 — one bad job must not stop the loop
                        logger.exception("Learning job %s crashed", name)
                        state["last_status"] = "error"
                        state["last_error"] = "unhandled exception — see logs"
                        state["last_run"] = datetime.now(UTC)
            await asyncio.sleep(self._tick)

    async def _run_tracked(
        self, name: str, fn: Callable[[], dict[str, Any]]
    ) -> dict[str, Any]:
        """Run a *synchronous* job in a worker thread, recording bookkeeping."""
        return await self._run_recorded(name, lambda: asyncio.to_thread(fn))

    async def _run_tracked_async(
        self, name: str, factory: Callable[[], Any], *, record: bool = True
    ) -> dict[str, Any]:
        """Run an *async* job on the app's event loop.

        Async jobs must not be pushed through ``asyncio.run`` in a worker thread:
        the shared async engine's connections are bound to the app's loop, and a
        fresh loop fails with "attached to a different loop".

        ``record=False`` means the job writes its own ledger row (see
        :meth:`_run_recorded`).
        """
        return await self._run_recorded(name, factory, record=record)

    async def _run_recorded(
        self,
        name: str,
        invoke: Callable[[], Any],
        *,
        record: bool = True,
    ) -> dict[str, Any]:
        """Execute *invoke*, record bookkeeping and a ``learning_runs`` row.

        ``record=False`` is for a job that writes its own ledger row: the
        bookkeeping below still happens, but the loop does not add a second row
        for the same pass.  ``enrich`` is the one job that does this (G-6): every
        enrichment pass records itself in ``enrichment_jobs`` from inside the
        pipeline, so a loop-written ``learning.enrich`` row beside it would be
        the same pass counted twice.  ``vibe-backfill`` and ``digest`` write
        their rows themselves on the same principle.
        """
        state = self._jobs[name]
        started = datetime.now(UTC)
        try:
            result = await invoke()
            status = (
                str(result.get("status", "success"))
                if isinstance(result, dict)
                else "success"
            )
        except Exception as exc:  # noqa: BLE001 — recorded, retried next tick
            logger.exception("Learning job %s failed", name)
            state["last_run"] = started
            state["last_status"] = "error"
            state["last_error"] = str(exc)[:500]
            state["runs"] += 1
            if record:
                self._record_run(
                    f"learning.{name}",
                    "error",
                    0,
                    0,
                    {"error": str(exc)[:500]},
                    started_at=started,
                    finished_at=datetime.now(UTC),
                )
            return {"status": "error", "error": str(exc)[:500]}

        state["last_run"] = started
        state["last_status"] = status
        state["last_error"] = None
        state["runs"] += 1
        processed = (
            int(result.get("items_processed", 0)) if isinstance(result, dict) else 0
        )
        created = int(result.get("items_created", 0)) if isinstance(result, dict) else 0
        if record:
            self._record_run(
                f"learning.{name}",
                status,
                processed,
                created,
                result if isinstance(result, dict) else {},
                started_at=started,
                finished_at=datetime.now(UTC),
            )
        return result if isinstance(result, dict) else {"status": status}

    @staticmethod
    def _record_run(
        kind: str,
        status: str,
        processed: int,
        created: int,
        details: dict[str, Any],
        *,
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
    ) -> None:
        """Write one ``learning_runs`` audit row (best-effort).

        The row carries what the page needs to account for the pass: rows in
        (``items_processed``), rows out (``items_created``), the status it
        earned, and the duration — ``started_at`` is the moment the job began
        and ``finished_at`` the moment it returned.  Both used to be ``now()``
        inside the same statement, so every row in the ledger claimed to have
        taken no time at all; that zero is why the page reads
        ``details->>'duration_seconds'`` first and shows an em dash when a row
        has neither.  A cost line is recorded when the job reports one (the
        LLM-spending jobs put ``cost_usd`` in their result); a job that spends
        nothing records none rather than a fabricated zero.
        """
        try:
            from spotify_ai.db.models import LearningRun
            from spotify_ai.db.session import sync_session_factory

            now = datetime.now(UTC)
            started = started_at or now
            finished = finished_at or now
            payload: dict[str, Any] = dict(details)
            payload.setdefault("duration_seconds", _seconds_between(started, finished))
            with sync_session_factory() as db:
                db.add(
                    LearningRun(
                        kind=kind,
                        status=status,
                        started_at=started,
                        finished_at=finished,
                        items_processed=processed,
                        items_created=created,
                        details=payload,
                    )
                )
                db.commit()
        except Exception:  # noqa: BLE001 — auditing must never break the job
            logger.warning("Could not record learning run for %s", kind)

    # ── Jobs ────────────────────────────────────────────────────────────────

    async def _job_ingest(self) -> dict[str, Any]:
        """Pull new plays, likes, library rows and artist genres."""

        def _run() -> dict[str, Any]:
            from spotify_ai.db.session import sync_session_factory
            from spotify_ai.services.ingest_service import SpotifyIngestService

            with sync_session_factory() as db:
                result = SpotifyIngestService.run_due(db)
                ran = result.get("ran", []) if isinstance(result, dict) else []
                return {
                    "status": "success",
                    "items_processed": len(ran),
                    "details": result,
                }

        result = await self._run_tracked("ingest", _run)
        # F-9: a sync that brought in new likes, follows or memberships is worth
        # remembering.  This runs after the audit row, never instead of it, and
        # the write-back swallows its own failures.
        await self._write_back_ingest(result)
        return result

    async def _write_back_ingest(self, result: dict[str, Any]) -> None:
        """Remember what the ingest run brought in, and any unremembered signals."""
        from spotify_ai.ai.memory.write_back import default_write_back

        try:
            details = result.get("details") if isinstance(result, dict) else None
            write_back = default_write_back()
            if isinstance(details, dict):
                await write_back.from_ingest_result(details)
            # Feedback is the fourth source, and it is observed here because this
            # is the job that watches for new activity; the cursor in
            # ``sync_state`` keeps every signal to exactly one memory.
            await write_back.from_recent_feedback()
        except Exception:  # noqa: BLE001 — the sync succeeded; this is decoration
            logger.warning("Memory write-back after ingest failed", exc_info=True)

    async def _job_enrich(self) -> dict[str, Any]:
        """Run the enrichment pipeline for tracks that still lack data."""

        async def _run() -> dict[str, Any]:
            from spotify_ai.db.session import async_session_factory
            from spotify_ai.enrichment.pipeline import EnrichmentPipeline

            async with async_session_factory() as session:
                pipeline = EnrichmentPipeline(settings=self._settings)
                result = await pipeline.run_all(
                    session=session,
                    mode=self._settings.enrichment_scheduler_mode,
                    limit=self._settings.enrichment_scheduler_limit,
                )
                # F-9: the run's own result carries the tracks whose sound data
                # it just filled in; the write-back remembers the most-played
                # one of them.  It never raises, so the run's outcome stands.
                await self._write_back_enrichment(result)
                return {
                    "status": "success",
                    "items_processed": result.tracks_processed,
                    "items_created": result.vibe_enriched + result.lyrics_enriched,
                    "errors": result.errors,
                    # G-6: the pass's own accounting, so the loop's state and the
                    # ledger agree on what the pass did.
                    "rows_in": result.tracks_processed
                    + result.vibe_tracks_seen
                    + result.audio_tracks_seen,
                    "rows_out": result.lyrics_enriched
                    + result.cultural_enriched
                    + result.vibe_enriched
                    + result.audio_enriched
                    + result.tracks_stats_updated
                    + result.scraper_references_stored,
                }

        # The pipeline records the pass itself, in ``enrichment_jobs`` (G-6), so
        # this loop must not add a ``learning.enrich`` row for the same pass:
        # one pass, one row.  The bookkeeping below still runs either way.
        return await self._run_tracked_async("enrich", _run, record=False)

    async def _write_back_enrichment(self, result: Any) -> None:
        """Remember the most-played, newly-enriched track of one run."""
        from spotify_ai.ai.memory.write_back import default_write_back

        try:
            await default_write_back().from_enrichment_result(result)
        except Exception:  # noqa: BLE001 — the pass succeeded; this is decoration
            logger.warning("Memory write-back after enrichment failed", exc_info=True)

    async def _job_taste(self) -> dict[str, Any]:
        """Recompute the taste model from all evidence streams."""

        def _run() -> dict[str, Any]:
            from spotify_ai.db.session import sync_session_factory
            from spotify_ai.services.taste_engine import TasteEngine

            with sync_session_factory() as db:
                profile = TasteEngine.compute_profile(
                    db,
                    lookback_days=self._settings.taste_lookback_days,
                    half_life_days=self._settings.taste_half_life_days,
                )
                return {
                    "status": "success",
                    "items_processed": profile.get("sample_plays", 0),
                    "version": profile.get("version"),
                    "confidence": profile.get("confidence"),
                }

        return await self._run_tracked("taste", _run)

    async def _job_snapshots(self) -> dict[str, Any]:
        """Roll the current period into a snapshot and refresh drift scores."""

        def _run() -> dict[str, Any]:
            from spotify_ai.db.session import sync_session_factory
            from spotify_ai.services.taste_engine import TasteEngine

            with sync_session_factory() as db:
                snapshots = TasteEngine.build_snapshots(db, mode="year")
                return {
                    "status": "success",
                    "items_processed": len(snapshots),
                }

        return await self._run_tracked("snapshots", _run)

    async def _job_vibe_backfill(self) -> dict[str, Any]:
        """Embed the played catalogue that lacks a vibe vector (roadmap B-10).

        Deliberately **not** routed through ``_run_recorded``: this job writes
        its own ``learning_runs`` row (kind ``vibe.backfill``) with its token and
        cost accounting, and it is scheduled by Cloud Scheduler rather than by
        this in-process loop, so it is not in :attr:`_jobs`.
        """

        async def _run() -> dict[str, Any]:
            from spotify_ai.db.session import async_session_factory
            from spotify_ai.jobs.vibe_backfill import VibeBackfillJob

            async with async_session_factory() as session:
                return await VibeBackfillJob(settings=self._settings).run(session)

        return await _run()

    async def _job_digest(self) -> dict[str, Any]:
        """Produce and deliver the weekly digest (roadmap G-4).

        Same shape as ``_job_vibe_backfill`` and for the same two reasons: the
        digest job records its own ``learning_runs`` row (kind
        ``digest.weekly``) — the very row the in-app page reads — so routing it
        through ``_run_recorded`` would write a second, emptier row beside it;
        and its schedule is Cloud Scheduler (``deploy/gcp/jobs.sh``, Mondays
        07:00), not this loop's timers.
        """

        async def _run() -> dict[str, Any]:
            from spotify_ai.db.session import async_session_factory
            from spotify_ai.jobs.weekly_digest import WeeklyDigestJob

            async with async_session_factory() as session:
                return await WeeklyDigestJob(settings=self._settings).run(session)

        return await _run()

    async def _job_archive(self) -> dict[str, Any]:
        """Catch each weekly/rolling playlist before Spotify rotates it (roadmap G-2).

        Same shape as ``_job_discover``: the job records its own ``learning_runs``
        row (kind ``archive.capture``) — the row the *next* run reads its
        fingerprints out of, which is what makes a rotation detectable — so routing
        it through ``_run_recorded`` would write a second, emptier row beside it.
        Its schedule is Cloud Scheduler (``deploy/gcp/jobs.sh``, weekly) rather than
        this loop's timers.

        The job never raises for a Spotify refusal: it reports ``status='error'``,
        which the CLI turns into a non-zero exit, which is what A-9's policy reads.
        """
        from spotify_ai.jobs.archive_automations import (
            ArchiveAutomationJob,
            LiveArchivePort,
        )

        port = LiveArchivePort()
        report = await ArchiveAutomationJob(port).run()
        return {
            "status": report.status,
            "captures": report.captured,
            "rotations": report.rotations,
            "items_archived": report.archive_items,
            "error": report.error,
        }

    async def _job_discover(self) -> dict[str, Any]:
        """Build today's Discover Daily list and record it (roadmap G-1).

        Same shape as ``_job_digest`` and for the same reasons: the job records
        its own ``learning_runs`` row (kind ``discover.daily``) — the row the read
        path looks a date's list up in — so routing it through ``_run_recorded``
        would write a second, emptier row beside it; and its schedule is Cloud
        Scheduler (``deploy/gcp/jobs.sh``, daily), not this loop's timers.

        A build that fails comes back as ``status='error'`` — the job handles its
        own failure so the ledger row exists — and the CLI's exit code fails the
        execution, which is the two halves of A-9.
        """

        async def _run() -> dict[str, Any]:
            from spotify_ai.db.session import async_session_factory
            from spotify_ai.jobs.discover_daily import DiscoverDailyJob

            async with async_session_factory() as session:
                return await DiscoverDailyJob(settings=self._settings).run(session)

        return await _run()

    async def _job_drift_notify(self) -> dict[str, Any]:
        """Tell the owner when their listening drift crossed the threshold (G-5).

        Same shape as ``_job_digest`` and for the same three reasons: the job
        records its own ``learning_runs`` row (kind ``drift.notify``) so routing
        it through ``_run_recorded`` would write a second, emptier row beside it;
        it is not in :attr:`_jobs`, so it is scheduled by Cloud Scheduler
        (``deploy/gcp/jobs.sh``, Mondays 08:00) rather than by this loop's
        timers; and its delivery is G-4's channel, resolved inside the job.

        A muted owner makes the run a ``success`` with ``notified=false`` and
        ``reason='muted'``: silence is the desired outcome, not a failure, and
        the job records that it deliberately did not touch a channel.
        """

        async def _run() -> dict[str, Any]:
            from spotify_ai.db.session import async_session_factory
            from spotify_ai.jobs.drift_notify import DriftNotifyJob

            async with async_session_factory() as session:
                return await DriftNotifyJob(settings=self._settings).run(session)

        return await _run()

    async def _job_memory_rebuild(self) -> dict[str, Any]:
        """Rebuild the semantic index from the three activity tables (roadmap F-7).

        The index is a *derived* store: ``listening_history``, ``chat_messages``
        and ``app_feedback`` are the truth and ``conversation_memory`` is an
        index over it, so deleting that index and running this job must bring it
        back — see :mod:`spotify_ai.ai.memory.rebuild`.  Like ``digest`` and
        ``cost`` it is not in :attr:`_jobs`: a rebuild is an operator action or a
        post-migration step, not a tick on a timer.  It reports rows in and rows
        out, and running it twice writes nothing the second time.
        """

        async def _run() -> dict[str, Any]:
            from spotify_ai.ai.memory.rebuild import rebuild_job

            return await rebuild_job()

        return await _run()

    async def _job_memory_synthesis(self) -> dict[str, Any]:
        # Daily long-memory synthesis: clusters atomic memories and writes insights.
        async def _run() -> dict[str, Any]:
            from spotify_ai.ai.embedding import EmbeddingService
            from spotify_ai.ai.memory import build_memory_store
            from spotify_ai.ai.memory.hindsight import (
                HindsightMemoryStore,
                prune_duplicate_boilerplate,
                run_hindsight_synthesis,
            )
            from spotify_ai.ai.memory.store import MemoryStore
            from spotify_ai.db.session import async_session_factory

            store = build_memory_store(
                MemoryStore(embed_service=EmbeddingService()),
                settings=self._settings,
            )
            mirror = store if isinstance(store, HindsightMemoryStore) else None
            async with async_session_factory() as session:
                await prune_duplicate_boilerplate(session)
                results = await run_hindsight_synthesis(
                    session,
                    min_cluster_size=2,
                    force=False,
                    store=mirror,
                )
                await session.commit()
            return {
                "status": "success",
                "items_processed": len(results or []),
                "items_created": len(results or []),
            }

        result = await _run()
        state = self._jobs.get("memory-synthesis")
        if state is not None:
            state["last_run"] = datetime.now(UTC)
            state["last_status"] = str(result.get("status", "success"))
            state["last_error"] = None
            state["runs"] = int(state.get("runs") or 0) + 1
        return result

    async def _job_cost(self) -> dict[str, Any]:
        """Check the month's spend and fire the 50/80/100 % alerts (roadmap H-8).

        Deliberately **not** routed through ``_run_recorded``: this job *is* the
        cost report, and it already writes its own ``learning_runs`` row
        (``kind='cost.alert'``) per threshold it fires.  A second row saying
        "the alert job ran" would be the noise the alerts are supposed to cut
        through.
        """

        def _run() -> dict[str, Any]:
            from spotify_ai.services.cost_guardrails import CostGuardrails

            return CostGuardrails(settings=self._settings).check()

        result = await asyncio.to_thread(_run)
        result["job"] = "cost"
        return result
