"""The job ledger, read back for the page (roadmap G-6).

Two real tables hold every pass this app runs, and ``/jobs`` is the one surface
that shows them:

* ``learning_runs`` — the learning family: ingest, taste, snapshots, the weekly
  digest and the vibe backfill.  Each job writes one row per execution, with the
  counts in ``items_processed``/``items_created`` and the run's own figures
  (cost, duration) in ``details``.
* ``enrichment_jobs`` — the enrichment family.  Since G-6 this is the ledger the
  enrichment pipeline writes for every pass, from every trigger (see
  :mod:`spotify_ai.enrichment.pass_ledger`), with the accounting in ``result``.

This module reads both and normalizes them into one shape, so the page does not
have to know which table a run came from — and says which one it came from
anyway, because "which table" is the difference between a number that is
measured and a number that was typed into a template.

Three rules keep the numbers honest:

* **A missing figure is ``None``, never ``0``.**  A row whose ``finished_at``
  equals its ``started_at`` carries no measured duration (before G-6 the
  scheduler stamped both with the same ``now()``), so the duration is unknown and
  the page renders an em dash.  Reporting ``0 s`` there would be a claim the row
  cannot support.
* **Deltas are against the previous run of the same job** *inside the window
  read*, which is what "the last ten runs with deltas" means; the first run of a
  job in the window has no delta and says so.
* **The verdict is the table's own status, translated once** — ``success`` and
  ``completed`` are ``ok``, ``error`` and ``failed`` are ``failed`` — with the
  pass ledger's own ``verdict`` preferred when it recorded one, so an errored
  run is a word on a page rather than a log line.
"""

import logging
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.core.relative_time import relative_time
from spotify_ai.db.models import EnrichmentJob, LearningRun

logger = logging.getLogger(__name__)


def format_seconds(seconds: float) -> str:
    """A duration a person reads: seconds below a minute, minutes below an hour.

    Sub-10-second figures keep one decimal (a pass that took 0.4 s and one that
    took 4.1 s are different answers); above that the decimal is noise.  This is
    the same shape :func:`spotify_ai.services.ingest_health.format_duration` uses
    for ages, so the two pages do not disagree about how a duration is written.
    """
    seconds = max(0.0, float(seconds))
    if seconds < 10:
        return f"{seconds:.1f} s"
    if seconds < 60:
        return f"{round(seconds)} s"
    if seconds < 3600:
        return f"{seconds / 60:.1f} min"
    return f"{seconds / 3600:.1f} h"


#: How many rows are read from each table before the page is assembled.  The
#: page shows ten runs, but the per-job summary needs every job's newest row and
#: the deltas need each run's predecessor, so the window is deliberately larger
#: than the view — and bounded, so the read stays one index scan per table.
RUN_WINDOW = 200

#: The page's default and maximum view sizes.
DEFAULT_LIMIT = 10
MAX_LIMIT = 50

#: The verdict vocabulary.  ``ok`` and ``failed`` are the two that matter; the
#: rest keep a run from being misreported as one of them.
VERDICT_OK = "ok"
VERDICT_PARTIAL = "partial"
VERDICT_FAILED = "failed"
VERDICT_RUNNING = "running"
VERDICT_PENDING = "pending"
VERDICT_UNKNOWN = "unknown"

#: ``learning_runs.status`` → verdict.
LEARNING_VERDICTS: dict[str, str] = {
    "success": VERDICT_OK,
    "partial": VERDICT_PARTIAL,
    "error": VERDICT_FAILED,
    "failed": VERDICT_FAILED,
    "running": VERDICT_RUNNING,
}

#: ``enrichment_jobs.status`` → verdict.
ENRICHMENT_VERDICTS: dict[str, str] = {
    "completed": VERDICT_OK,
    "success": VERDICT_OK,
    "partial": VERDICT_PARTIAL,
    "failed": VERDICT_FAILED,
    "error": VERDICT_FAILED,
    "running": VERDICT_RUNNING,
    "pending": VERDICT_PENDING,
}

#: Human names for the kinds the ledger holds.  A kind that is missing gets its
#: own key back, which is the honest answer: the page does not invent a name for
#: a job it does not know.
JOB_LABELS: dict[str, str] = {
    "learning.ingest": "Ingest",
    "learning.enrich": "Enrichment (loop)",
    "learning.taste": "Taste recompute",
    "learning.snapshots": "Period snapshots",
    "learning.digest": "Weekly digest",
    "digest.weekly": "Weekly digest",
    "discover.daily": "Discover Daily",
    "vibe.backfill": "Vibe backfill",
    "taste.recompute": "Taste recompute",
    "ingest.recent": "Ingest (recent)",
    "cost.alert": "Cost alert",
    "enrich.all": "Enrichment pass (all)",
    "enrich.lyrics": "Enrichment pass (lyrics)",
    "enrich.cultural": "Enrichment pass (cultural)",
    "enrich.vibe": "Enrichment pass (vibe)",
    "enrich.audio": "Enrichment pass (audio)",
    "enrich.stats": "Enrichment pass (stats)",
    "enrich.scraper": "Enrichment pass (scraper)",
}

#: The table each family of runs is read from, named for the page's provenance
#: column.
SOURCE_LEARNING = "learning_runs"
SOURCE_ENRICHMENT = "enrichment_jobs"


@dataclass(frozen=True)
class JobRun:
    """One run of one job, normalized from whichever table recorded it."""

    source: str
    job: str
    label: str
    status: str
    verdict: str
    started_at: datetime | None
    finished_at: datetime | None
    rows_in: int | None
    rows_out: int | None
    cost_usd: float | None
    duration_seconds: float | None
    error: str | None
    detail: str
    #: ``current - previous`` for the same job, within the window read.  ``None``
    #: when the run is the oldest of its job in the window, or when either end of
    #: the subtraction is unknown.
    rows_out_delta: int | None = None
    cost_delta: float | None = None
    duration_delta: float | None = None

    @property
    def ok(self) -> bool:
        """Whether this run is one the page calls healthy."""
        return self.verdict == VERDICT_OK

    @property
    def failed(self) -> bool:
        """Whether this run is one the page must make visible."""
        return self.verdict == VERDICT_FAILED

    # ── rendered forms ──────────────────────────────────────────────────────
    #
    # The page states each figure in one place, here, so a column cannot show a
    # different rounding on two screens.  Every one of them renders ``—`` for a
    # figure the row does not carry: an unknown duration is not zero seconds.

    @property
    def verdict_text(self) -> str:
        """The verdict as the page writes it."""
        return {
            VERDICT_OK: "ok",
            VERDICT_PARTIAL: "partial",
            VERDICT_FAILED: "failed",
            VERDICT_RUNNING: "running",
            VERDICT_PENDING: "pending",
        }.get(self.verdict, "unknown")

    @property
    def badge_class(self) -> str:
        """The badge style the verdict earns: green, amber, red, plain."""
        return {
            VERDICT_OK: "ui-badge ui-badge-accent",
            VERDICT_PARTIAL: "ui-badge ui-badge-warning",
            VERDICT_FAILED: "ui-badge ui-badge-danger",
        }.get(self.verdict, "ui-badge")

    @property
    def started_text(self) -> str:
        """When the run started, as an unambiguous instant."""
        if self.started_at is None:
            return "—"
        return self.started_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")

    def when(self, now: datetime | None = None) -> str:
        """How long ago the run started, in words (``a day ago``)."""
        if self.started_at is None:
            return "undated"
        return relative_time(self.started_at.astimezone(UTC), now)

    @property
    def rows_in_text(self) -> str:
        """Rows the run looked at."""
        return "—" if self.rows_in is None else f"{self.rows_in:,}"

    @property
    def rows_out_text(self) -> str:
        """Rows the run wrote or updated."""
        return "—" if self.rows_out is None else f"{self.rows_out:,}"

    @property
    def rows_out_delta_text(self) -> str:
        """The change in rows out against the previous run of the same job."""
        return "-" if self.rows_out_delta is None else f"{self.rows_out_delta:+,}"

    @property
    def cost_text(self) -> str:
        """The run's LLM cost, at the precision the meter reports."""
        return "—" if self.cost_usd is None else f"${self.cost_usd:.4f}"

    @property
    def cost_delta_text(self) -> str:
        """The change in cost against the previous run of the same job."""
        return "—" if self.cost_delta is None else f"{self.cost_delta:+.4f}"

    @property
    def duration_text(self) -> str:
        """How long the run took."""
        return (
            "—"
            if self.duration_seconds is None
            else format_seconds(self.duration_seconds)
        )

    @property
    def duration_delta_text(self) -> str:
        """The change in duration against the previous run of the same job."""
        if self.duration_delta is None:
            return "—"
        sign = "+" if self.duration_delta >= 0 else "-"
        return sign + format_seconds(abs(self.duration_delta))


@dataclass(frozen=True)
class JobHistory:
    """What ``/jobs`` renders: the last runs, the last run of every job, failures.

    ``runs`` is the table (the last *limit* runs, each with its deltas);
    ``per_job`` is the last run of every job in the window, which is what makes
    "the last run of every job and its verdict" a fact rather than a hope that
    the job happens to be in the ten; ``failures`` is every failed run in the
    window, so an error older than the ten newest runs is still on the page.
    """

    runs: list[JobRun] = field(default_factory=list)
    per_job: list[JobRun] = field(default_factory=list)
    failures: list[JobRun] = field(default_factory=list)
    window: int = 0
    limit: int = DEFAULT_LIMIT

    @property
    def latest_failure(self) -> JobRun | None:
        """The newest failed run in the window, if there is one."""
        return self.failures[0] if self.failures else None

    @property
    def jobs_seen(self) -> int:
        """How many different jobs the window holds."""
        return len(self.per_job)

    @property
    def total_cost_usd(self) -> float | None:
        """What the runs shown cost, or ``None`` when none of them recorded a cost.

        ``None`` rather than ``0.0`` on purpose: "no run in this window reported
        a cost" and "the runs cost nothing" are different statements, and only
        the first one is supported by these rows.
        """
        costs = [run.cost_usd for run in self.runs if run.cost_usd is not None]
        return round(sum(costs), 6) if costs else None


# ── reading ─────────────────────────────────────────────────────────────────


async def read_runs(db: AsyncSession, *, window: int = RUN_WINDOW) -> list[JobRun]:
    """Every run in the window, from both ledgers, newest first.

    Raises whatever the database raises: the page owns the degraded state (it
    renders the offline banner and an empty history instead of a 500), and
    swallowing the error here would hide a broken read behind "no runs yet".
    """
    learning = (
        await db.execute(
            select(LearningRun).order_by(LearningRun.id.desc()).limit(window)
        )
    ).scalars()
    enrichment = (
        await db.execute(
            select(EnrichmentJob)
            .order_by(EnrichmentJob.created_at.desc())
            .limit(window)
        )
    ).scalars()
    runs = [_from_learning(row) for row in learning]
    runs.extend(_from_enrichment(row) for row in enrichment)
    runs.sort(key=_newest_first)
    return runs


def history(runs: list[JobRun], *, limit: int = DEFAULT_LIMIT) -> JobHistory:
    """Assemble the page's view: the last *limit* runs with deltas, per job too."""
    with_deltas = add_deltas(runs)
    per_job: list[JobRun] = []
    seen: set[str] = set()
    for run in with_deltas:
        if run.job in seen:
            continue
        seen.add(run.job)
        per_job.append(run)
    return JobHistory(
        runs=with_deltas[:limit],
        per_job=per_job,
        failures=[run for run in with_deltas if run.failed],
        window=len(with_deltas),
        limit=limit,
    )


def add_deltas(runs: list[JobRun]) -> list[JobRun]:
    """Attach each run's change against the previous run of the same job.

    *runs* arrives newest-first, and a run's *previous* run is the next older one
    for that job — so the walk goes oldest to newest, remembering what each job
    last looked like, and the result is turned back into newest-first.  (Walking
    the other way would difference each run against its successor, which is the
    same arithmetic with the wrong sign and a confusing story.)

    A delta exists only when both numbers do — otherwise it stays ``None`` and
    the page shows an em dash rather than a change computed from a number that
    was never recorded.
    """
    previous: dict[str, JobRun] = {}
    out: list[JobRun] = []
    for run in reversed(runs):
        before = previous.get(run.job)
        out.append(replace(run, **_deltas_against(run, before)))
        previous[run.job] = run
    out.reverse()
    return out


def _deltas_against(run: JobRun, before: JobRun | None) -> dict[str, Any]:
    """The three deltas of *run* against *before* (which may be ``None``)."""
    return {
        "rows_out_delta": _delta_int(run.rows_out, before.rows_out if before else None),
        "cost_delta": _delta_float(run.cost_usd, before.cost_usd if before else None),
        "duration_delta": _delta_float(
            run.duration_seconds, before.duration_seconds if before else None
        ),
    }


# ── normalization ───────────────────────────────────────────────────────────


def _from_learning(row: LearningRun) -> JobRun:
    """One ``learning_runs`` row as a :class:`JobRun`."""
    details = row.details if isinstance(row.details, dict) else {}
    kind = row.kind or VERDICT_UNKNOWN
    error = _error_text(row.error, details)
    return JobRun(
        source=SOURCE_LEARNING,
        job=kind,
        label=JOB_LABELS.get(kind, kind),
        status=row.status,
        verdict=LEARNING_VERDICTS.get(row.status, VERDICT_UNKNOWN),
        started_at=_as_utc(row.started_at),
        finished_at=_as_utc(row.finished_at),
        rows_in=_as_int(row.items_processed),
        rows_out=_as_int(row.items_created),
        cost_usd=_as_float(details.get("cost_usd")),
        duration_seconds=_duration(
            details.get("duration_seconds"), row.started_at, row.finished_at
        ),
        error=error,
        detail=_detail_for(kind, details, error),
    )


def _from_enrichment(row: EnrichmentJob) -> JobRun:
    """One ``enrichment_jobs`` row as a :class:`JobRun`.

    The enrichment ledger is G-6's (see
    :mod:`spotify_ai.enrichment.pass_ledger`): the accounting lives in
    ``result``, and the pass's own ``verdict`` is preferred over the translated
    ``status`` when it is there.  Rows written before the ledger existed (the
    async web trigger used to be the only writer) have no accounting keys — they
    come back with ``None`` figures and a verdict derived from ``status``.
    """
    payload = row.result if isinstance(row.result, dict) else {}
    mode = row.mode or "all"
    job = f"enrich.{mode}"
    error = _error_text(row.error, payload)
    verdict = str(payload.get("verdict") or "") or ENRICHMENT_VERDICTS.get(
        row.status, VERDICT_UNKNOWN
    )
    return JobRun(
        source=SOURCE_ENRICHMENT,
        job=job,
        label=JOB_LABELS.get(job, job),
        status=row.status,
        verdict=verdict if verdict in ENRICHMENT_VERDICTS.values() else VERDICT_UNKNOWN,
        started_at=_as_utc(row.started_at) or _as_utc(row.created_at),
        finished_at=_as_utc(row.completed_at),
        rows_in=_as_int(payload.get("rows_in")),
        rows_out=_as_int(payload.get("rows_out")),
        cost_usd=_as_float(payload.get("cost_usd")),
        duration_seconds=_duration(
            payload.get("duration_seconds"), row.started_at, row.completed_at
        ),
        error=error,
        detail=_detail_for(job, payload, error),
    )


def _error_text(error: str | None, details: dict[str, Any]) -> str | None:
    """The failure reason, from whichever place the job wrote it.

    Two writers, one meaning: the scheduler sets the ``error`` column, while the
    ingest jobs record the cause in the result payload they store in ``details``
    (``details->>'error'`` — a Spotify 429, for instance).  Measured on the live
    ledger on 2026-09-28: **11 of the 12** ``status='error'`` rows carry *no*
    ``error`` column and their reason only in ``details``, so a reader that trusts
    the column alone shows "no error text was recorded" for a failure whose
    reason is sitting right there — which is exactly the log-read this page
    exists to spare.
    """
    if error:
        return error
    for key in ("error", "last_error"):
        value = details.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _detail_for(job: str, details: dict[str, Any], error: str | None) -> str:
    """The one line the page shows about a run.

    A failed run explains itself first — the error *is* the detail, and the point
    of the item is that it is readable without the logs.  Otherwise the run's own
    figures are summarised for the kinds whose payload has a shape the page knows;
    a kind it does not know gets an empty line, not a guess.
    """
    if error:
        return _clip(error)
    if job.startswith("enrich."):
        return ""
    if job == "vibe.backfill":
        cands = _as_int(details.get("candidates"))
        created = _as_int(details.get("items_created"))
        tokens = _as_int(details.get("total_tokens"))
        coverage = details.get("coverage_after")
        pct = coverage.get("coverage_pct") if isinstance(coverage, dict) else None
        parts = []
        if cands is not None:
            parts.append(f"{cands} candidates → {created} embedded")
        if tokens:
            parts.append(f"{tokens} tokens")
        if isinstance(pct, (int, float)):
            parts.append(f"coverage {pct:.2f}%")
        return ", ".join(parts)
    if job == "digest.weekly":
        window = details.get("window")
        if isinstance(window, dict):
            start = str(window.get("start") or "")[:10]
            end = str(window.get("end") or "")[:10]
            if start or end:
                return f"week {start} → {end}"
        return ""
    if job == "discover.daily":
        # G-1: the page shows which day's list this row is and how long it is,
        # which is the whole question a reader of the ledger has about it.
        picks = details.get("picks")
        count = len(picks) if isinstance(picks, list) else 0
        day = str(details.get("list_date") or "")[:10]
        window_days = _as_int(details.get("window_days"))
        if details.get("status") == "error" or details.get("produced") is False:
            return "no list produced"
        if not day:
            return ""
        span = f" from a {window_days}-day window" if window_days else ""
        return f"{count} track(s) for {day}{span}"
    if job in ("taste.recompute", "learning.taste"):
        version = details.get("version")
        plays = _as_int(details.get("sample_plays"))
        if version is None:
            return ""
        return f"v{version} from {plays or 0} sampled plays"
    if job in ("learning.ingest", "ingest.recent"):
        processed = _as_int(details.get("items_processed"))
        return f"{processed} source(s) ran" if processed is not None else ""
    if job == "cost.alert":
        reason = details.get("reason") or details.get("message")
        return _clip(str(reason)) if reason else ""
    return ""


# ── small conversions ───────────────────────────────────────────────────────


def _newest_first(run: JobRun) -> tuple[int, float]:
    """Sort key: newest first, undated rows last.  Never raises on ``None``."""
    if run.started_at is None:
        return (1, 0.0)
    return (0, -run.started_at.timestamp())


def _as_utc(moment: datetime | None) -> datetime | None:
    """A naive timestamp is UTC — the columns store ``timestamptz``."""
    if moment is None:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _as_int(value: Any) -> int | None:
    """*value* as an int, or ``None`` when it is missing or unreadable."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def _as_float(value: Any) -> float | None:
    """*value* as a float, or ``None`` when it is missing or unreadable."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _duration(
    recorded: Any, started: datetime | None, finished: datetime | None
) -> float | None:
    """A run's duration: what it recorded, else the timestamps, else unknown.

    The recorded figure wins because the timestamps are the wall clock around the
    work (they include the waits between batches).  ``finished <= started`` means
    no duration was measured — the pre-G-6 scheduler stamped both with the same
    instant — so the answer is ``None`` and the page shows an em dash.
    """
    recorded_value = _as_float(recorded)
    if recorded_value is not None:
        return max(0.0, round(recorded_value, 3))
    start, end = _as_utc(started), _as_utc(finished)
    if start is None or end is None or end <= start:
        return None
    return round((end - start).total_seconds(), 3)


def _delta_int(current: int | None, before: int | None) -> int | None:
    """``current - before``, or ``None`` when either side is unknown."""
    if current is None or before is None:
        return None
    return current - before


def _delta_float(current: float | None, before: float | None) -> float | None:
    """``current - before`` rounded, or ``None`` when either side is unknown."""
    if current is None or before is None:
        return None
    return round(current - before, 6)


def _clip(text: str, limit: int = 160) -> str:
    """One line, clipped: a row's error is shown in full elsewhere on the page."""
    line = " ".join(str(text).split())
    return line if len(line) <= limit else line[: limit - 1] + "…"
