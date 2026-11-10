"""Ingest health — is the rail current, per category, and is a press safe?

Roadmap G-7.  The ingest rail exists (``SpotifyIngestService``, cursors,
``sync_state``) and it runs on a timer, but nothing told the owner when it
stalled: a category whose cursor stopped advancing looked exactly like a quiet
week.  This module answers three questions from the bookkeeping the rail already
writes, so the answer costs no new table:

* **What is the last success per category, and how often does it run?**  Each
  category's last *successful* run is read from ``sync_state`` — a row whose
  ``last_status`` is ``success`` or ``partial``.  A row that last *failed* is
  deliberately not treated as a success: the rail knows it tried, not when it
  last worked, and calling a failed attempt "fresh" is the exact false comfort
  this item exists to remove.
* **Is a category stale?**  A category is stale when its last success is older
  than its own interval, or when it has no success to point at (never run, or
  last run failed).  The interval is the same table the scheduler decides
  ``run_due`` with, so the surface and the loop can never disagree.
* **Is the surface's data out of date?**  :data:`SURFACE_SOURCES` names the
  categories each page renders from, so a page can mark only what it depends on.

The manual "sync now" is guarded by :class:`ManualSyncGate`, a non-blocking
single-flight: the first press becomes the leader and runs the work, and every
press that lands while a run is in flight is a follower that starts nothing.
:func:`execute_manual_sync` adds a Postgres advisory lock on top, so the guard
survives the process boundary too — the deployment runs a single uvicorn worker
(``deploy/gcp/Dockerfile``), but a second worker, a stray CLI invocation and a
retried request all funnel into the same one-run-per-burst behaviour.
"""

import logging
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar

from spotify_ai.services.ingest_service import SOURCE_INTERVALS, remediation_for

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: Human names for the ingest categories, keyed by their ``sync_state`` source.
SOURCE_LABELS: dict[str, str] = {
    "recently_played": "Recently played",
    "liked_songs": "Liked Songs",
    "playlists": "Playlists",
    "followed_artists": "Followed artists",
    "top_items": "Top items",
    "artist_genres": "Artist genres",
    # E-6 · the release rail.  Its own module owns the source key
    # (``services/releases.SOURCE``) and the interval it runs on; this is only
    # the name the surfaces print.
    "new_releases": "Releases",
}

#: ``sync_state.last_status`` values that mean "this category last worked".
#: ``partial`` counts: a category that returned some of its rows is current
#: enough to trust, and the missing rows are retried on the next interval.
SUCCESS_STATUSES: frozenset[str] = frozenset({"success", "partial"})

#: Which ingest categories each surface renders data from.  A surface uses this
#: to mark the categories whose freshness its own numbers depend on; a stale
#: ``playlists`` must not raise a warning over a page that shows no playlists.
SURFACE_SOURCES: dict[str, tuple[str, ...]] = {
    "dashboard": ("recently_played", "liked_songs", "artist_genres"),
    "insights": ("recently_played", "artist_genres"),
    "explore": ("recently_played", "artist_genres"),
    # E-6 · the releases surface renders nothing but this category's own payload,
    # so it is the one page whose data is entirely this one ingest's.
    "releases": ("new_releases",),
}

#: The advisory lock :func:`execute_manual_sync` takes, so two processes cannot
#: ingest at once.  Arbitrary but stable: change it only with a migration plan.
MANUAL_SYNC_LOCK_KEY = 778_207


def format_interval(seconds: int) -> str:
    """Render an interval as the schedule it means: ``every 15 min``.

    Read by a person deciding whether the rail is late, so the unit follows the
    magnitude: minutes below an hour, whole hours below a day, days beyond.
    """
    seconds = max(1, int(seconds))
    if seconds < 3600:
        return f"every {max(1, round(seconds / 60))} min"
    hours = seconds / 3600
    if abs(hours - round(hours)) < 1e-9:
        return f"every {int(round(hours))} h"
    return f"every {hours:g} h"


def format_duration(seconds: int) -> str:
    """Render an age/late-by as a short, human number and unit."""
    seconds = max(0, int(seconds))
    if seconds < 3600:
        return f"{max(1, round(seconds / 60))} min"
    if seconds < 86400:
        hours = seconds / 3600
        return f"{hours:.1f} h" if hours < 10 else f"{round(hours)} h"
    return f"{round(seconds / 86400)} d"


def _as_utc(moment: datetime | None) -> datetime | None:
    """A naive timestamp is UTC — the column stores ``timestamptz``.

    Postgres hands back aware values, but a row read through a driver that drops
    the offset (or a test that builds one by hand) would otherwise make the
    subtraction below raise instead of answering.
    """
    if moment is None:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


@dataclass(frozen=True)
class SourceHealth:
    """One ingest category's freshness, read from its ``sync_state`` row."""

    source: str
    label: str
    interval_seconds: int
    last_success_at: datetime | None
    last_attempt_at: datetime | None
    last_status: str | None
    last_error: str | None
    age_seconds: int | None
    stale: bool
    #: The ``sync_state.details`` payload, so the surfaces can read the
    #: ``root_cause`` the runner recorded without a second query.
    details: dict[str, Any] | None = None

    @property
    def interval_label(self) -> str:
        """The cadence, as the surface states it."""
        return format_interval(self.interval_seconds)

    @property
    def fresh(self) -> bool:
        """Whether the category is current — the inverse of :attr:`stale`."""
        return not self.stale

    @property
    def root_cause(self) -> str | None:
        """The stable code for why this category is behind, when one is known."""
        if isinstance(self.details, dict):
            value = self.details.get("root_cause")
            if isinstance(value, str) and value:
                return value
        return None

    @property
    def reason(self) -> str | None:
        """The diagnosis sentence: ``last_error``, or the stored details reason.

        ``last_error`` is written by the ingest on every failed run, so it is
        almost always the answer; ``details.reason`` covers a row written by a
        newer runner before ``last_error`` was populated.
        """
        if self.last_error:
            return self.last_error
        if isinstance(self.details, dict):
            value = self.details.get("reason")
            if isinstance(value, str) and value:
                return value
        return None

    @property
    def remediation(self) -> str:
        """What to do about :attr:`root_cause`, for the disclosure body."""
        return remediation_for(self.root_cause)

    @property
    def last_success_label(self) -> str:
        """The last success, stated for display, or ``never``."""
        if self.last_success_at is None:
            return "never"
        return self.last_success_at.strftime("%Y-%m-%d %H:%M UTC")

    @property
    def overdue_label(self) -> str:
        """Why the category is marked, in the fewest words that are true.

        For a stale category this is how far *past its own interval* the last
        success is — the number an owner acts on — not the raw age, which would
        read as "6.3 h overdue" for a category that runs every 6 h.
        """
        if self.last_success_at is None:
            if self.last_attempt_at is None:
                return "never synced"
            return "last run failed"
        if not self.stale:
            return "on time"
        late_by = (self.age_seconds or 0) - self.interval_seconds
        return f"{format_duration(late_by)} overdue"


def assess(
    source: str,
    *,
    interval: int,
    last_run_at: datetime | None,
    last_status: str | None,
    last_error: str | None = None,
    now: datetime | None = None,
    details: dict[str, Any] | None = None,
) -> SourceHealth:
    """Assess one category from its ``sync_state`` fields.

    The failure-to-succeed distinction is the whole point: a category whose last
    attempt errored has *no* trustworthy success time, so it is stale regardless
    of how recently it tried.
    """
    now = _as_utc(now) or datetime.now(UTC)
    last_attempt = _as_utc(last_run_at)
    succeeded = (last_status or "").lower() in SUCCESS_STATUSES
    last_success = last_attempt if succeeded else None
    reference = last_success or last_attempt
    age = int((now - reference).total_seconds()) if reference is not None else None
    if last_success is None:
        stale = True
    else:
        stale = (now - last_success).total_seconds() >= interval
    return SourceHealth(
        source=source,
        label=SOURCE_LABELS.get(source, source),
        interval_seconds=int(interval),
        last_success_at=last_success,
        last_attempt_at=last_attempt,
        last_status=last_status,
        last_error=last_error,
        age_seconds=age,
        stale=stale,
        details=details,
    )


def health_from_rows(
    rows: Iterable[Any], now: datetime | None = None
) -> list[SourceHealth]:
    """Assess every category, in the rail's own order, from ``sync_state`` rows.

    *rows* is any iterable of objects carrying ``source``, ``last_run_at``,
    ``last_status`` and ``last_error`` — the ``SyncState`` model, or a stand-in
    in a test.  A category with no row is assessed too, and comes back stale:
    "never synced" is a state the owner must be able to see, not an absence.
    """
    now = _as_utc(now) or datetime.now(UTC)
    by_source = {
        getattr(row, "source", None): row
        for row in rows
        if getattr(row, "source", None)
    }
    health: list[SourceHealth] = []
    for source, interval in SOURCE_INTERVALS.items():
        row = by_source.get(source)
        health.append(
            assess(
                source,
                interval=interval,
                last_run_at=getattr(row, "last_run_at", None) if row else None,
                last_status=getattr(row, "last_status", None) if row else None,
                last_error=getattr(row, "last_error", None) if row else None,
                now=now,
                details=getattr(row, "details", None) if row else None,
            )
        )
    return health


def stale_sources(health: Sequence[SourceHealth]) -> list[SourceHealth]:
    """The stale categories, in the order they were assessed."""
    return [entry for entry in health if entry.stale]


def surface_staleness(
    health: Sequence[SourceHealth], surface: str
) -> list[SourceHealth]:
    """The stale categories a named surface actually renders from.

    An unknown surface has no declared dependencies, so it marks nothing rather
    than marking everything: a page nobody mapped must not raise alarms.
    """
    wanted = SURFACE_SOURCES.get(surface, ())
    return [entry for entry in health if entry.source in wanted and entry.stale]


async def collect_health(db: Any, now: datetime | None = None) -> list[SourceHealth]:
    """Read ``sync_state`` and assess every category.

    *db* is an ``AsyncSession``.  The caller owns the degradation policy: this
    raises what the read raised, so a page can decide between "no data" and
    "all stale" rather than being handed the wrong one.
    """
    from sqlalchemy import select

    from spotify_ai.db.models import SyncState

    rows = (await db.execute(select(SyncState))).scalars().all()
    return health_from_rows(rows, now=now)


class ManualSyncGate:
    """Collapse concurrent "sync now" presses into a single ingest run.

    The classic double-press race: a second tap arrives before the first run has
    finished and two full ingest passes hit Spotify (and the lock-throttled API)
    at once.  The gate is a non-blocking single-flight — the first press is the
    *leader* and runs the work; every press while a run is in flight is a
    *follower* that starts nothing and is told so.  :attr:`starts` counts the
    leaders, which is what a test (or an operator) can assert against.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._starts = 0

    @property
    def running(self) -> bool:
        """Whether a run is in flight right now."""
        with self._lock:
            return self._running

    @property
    def starts(self) -> int:
        """How many runs this gate has started."""
        with self._lock:
            return self._starts

    def acquire(self) -> bool:
        """Become the leader, or return ``False`` if a run is in flight.

        A caller that gets ``True`` owns ``release()``; the try/finally in
        :meth:`run` is the reason a crash cannot leave the gate stuck closed.
        """
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._starts += 1
            return True

    def release(self) -> None:
        """Close the gate so the next press can start a run."""
        with self._lock:
            self._running = False

    def run(self, work: Callable[[], T]) -> tuple[bool, T | None]:
        """Run *work* once and report whether this caller was the leader.

        Returns ``(True, result)`` for the leader and ``(False, None)`` for a
        follower.  A raising *work* still releases the gate and re-raises, so a
        failed run does not wedge "sync now" until the process restarts.
        """
        if not self.acquire():
            return False, None
        try:
            return True, work()
        finally:
            self.release()


#: The process-wide gate the manual "sync now" route uses.  One gate per
#: process is the point: a test that wants isolation builds its own instance.
manual_sync_gate = ManualSyncGate()


def execute_manual_sync() -> dict[str, Any]:
    """Run every ingest category once, under a cross-process advisory lock.

    The lock is Postgres' session-scoped ``pg_try_advisory_lock``: it is taken
    on the session the sync runs on, so a second process (another worker, a
    stray CLI run, a retried request) sees ``already_running`` instead of
    ingesting alongside.  A run that raises, and the session closing, both
    release it — the lock can never outlive the work.
    """
    from sqlalchemy import text

    from spotify_ai.db.session import sync_session_factory
    from spotify_ai.services.ingest_service import SpotifyIngestService

    with sync_session_factory() as db:
        got = db.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": MANUAL_SYNC_LOCK_KEY}
        ).scalar()
        if not got:
            return {"status": "already_running", "ran": []}
        try:
            # A manual press asks for every category, not only the due ones:
            # the point of the button is a diagnosis of the whole rail.
            return SpotifyIngestService.run_due(db, force=True)
        finally:
            db.execute(
                text("SELECT pg_advisory_unlock(:key)"),
                {"key": MANUAL_SYNC_LOCK_KEY},
            )
            db.commit()
