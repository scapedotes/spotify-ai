"""G-7 · ingest health per category, and the manual sync's single-flight gate.

Two halves, tested at the two places the roadmap's acceptance criterion lands:

* the assessment — a category's last *success*, its interval, and whether it is
  stale, read from the same row the scheduler decides ``run_due`` with;
* the gate — a second press while a run is in flight starts nothing, which is
  the "double-pressing sync now starts one run" half of the criterion.
"""

import inspect
import threading
from datetime import UTC, datetime, timedelta

import pytest

from spotify_ai.db.models import SyncState
from spotify_ai.services import ingest_health
from spotify_ai.services.ingest_health import (
    SURFACE_SOURCES,
    ManualSyncGate,
    assess,
    format_duration,
    format_interval,
    health_from_rows,
    stale_sources,
    surface_staleness,
)
from spotify_ai.services.ingest_service import SOURCE_INTERVALS

NOW = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)


def _row(source: str, *, age_seconds: int, status: str = "success", error=None):
    """A ``sync_state`` row last touched *age_seconds* before :data:`NOW`."""
    return SyncState(
        source=source,
        last_run_at=NOW - timedelta(seconds=age_seconds),
        last_status=status,
        last_error=error,
    )


def _one(source: str, row) -> ingest_health.SourceHealth:
    """Assess a single category (the list is in the rail's order, not *row*'s)."""
    return next(
        entry for entry in health_from_rows([row], now=NOW) if entry.source == source
    )


# ── The catalog ─────────────────────────────────────────────────────────────


def test_every_ingest_category_has_a_label_and_an_interval():
    assert set(ingest_health.SOURCE_LABELS) == set(SOURCE_INTERVALS)


def test_every_surface_names_only_real_categories():
    known = set(SOURCE_INTERVALS)
    for surface, sources in SURFACE_SOURCES.items():
        assert sources, surface
        assert set(sources) <= known, surface


# ── Assessing one category ──────────────────────────────────────────────────


def test_a_recent_success_is_fresh_and_states_itself():
    health = health_from_rows([_row("recently_played", age_seconds=120)], now=NOW)[0]
    assert health.source == "recently_played"
    assert health.label == "Recently played"
    assert health.fresh is True
    assert health.stale is False
    assert health.age_seconds == 120
    assert health.last_success_label == "2026-09-28 11:58 UTC"
    assert health.interval_label == "every 15 min"
    assert health.overdue_label == "on time"


def test_a_success_older_than_its_own_interval_is_stale():
    # artist_genres runs every 6 h; 6 h + 20 min without a success is late.
    health = _one("artist_genres", _row("artist_genres", age_seconds=21600 + 1200))
    assert health.stale is True
    assert health.interval_label == "every 6 h"
    assert health.overdue_label == "20 min overdue"


def test_a_failed_attempt_is_never_reported_as_a_success():
    """The whole point: a failed run is not the same as a recent success."""
    row = _row("playlists", age_seconds=30, status="error", error="Spotify 429")
    health = _one("playlists", row)
    assert health.stale is True
    assert health.last_success_at is None
    assert health.last_success_label == "never"
    assert health.overdue_label == "last run failed"
    assert health.last_attempt_at is not None
    assert health.last_error == "Spotify 429"


def test_a_partial_run_counts_as_a_success():
    health = assess(
        "liked_songs",
        interval=1800,
        last_run_at=NOW - timedelta(seconds=90),
        last_status="partial",
        now=NOW,
    )
    assert health.stale is False
    assert health.last_success_label == "2026-09-28 11:58 UTC"


def test_a_naive_timestamp_is_read_as_utc_not_crashed_on():
    naive = (NOW - timedelta(seconds=120)).replace(tzinfo=None)
    health = assess(
        "recently_played",
        interval=900,
        last_run_at=naive,
        last_status="success",
        now=NOW,
    )
    assert health.age_seconds == 120
    assert health.stale is False


def test_a_category_that_never_ran_is_stale_not_absent():
    health = health_from_rows([], now=NOW)
    assert [entry.source for entry in health] == list(SOURCE_INTERVALS)
    assert all(entry.stale for entry in health)
    assert {entry.overdue_label for entry in health} == {"never synced"}
    assert {entry.last_success_label for entry in health} == {"never"}


def test_rows_that_are_not_ingest_categories_are_ignored():
    """``sync_state`` also stores the theme choice and the first-run flag."""
    rows = [
        _row("recently_played", age_seconds=60),
        SyncState(source="web_theme", last_run_at=NOW, last_status="success"),
        SyncState(source="onboarding", last_run_at=NOW, last_status="success"),
    ]
    health = health_from_rows(rows, now=NOW)
    assert [entry.source for entry in health] == list(SOURCE_INTERVALS)


def test_stale_sources_keeps_the_rails_own_order():
    rows = [
        _row("recently_played", age_seconds=60),
        _row("liked_songs", age_seconds=60),
        _row("playlists", age_seconds=30, status="error"),
        _row("top_items", age_seconds=10),
        _row("artist_genres", age_seconds=21600 + 600),
    ]
    stale = [entry.source for entry in stale_sources(health_from_rows(rows, now=NOW))]
    # ``followed_artists`` and E-6's ``new_releases`` have no row in this fixture,
    # and a category that has never run is stale by the rule, not absent from the
    # answer — so both are named, in the rail's order.
    assert stale == ["playlists", "followed_artists", "artist_genres", "new_releases"]


# ── Which surface depends on what ───────────────────────────────────────────


def test_a_surface_marks_only_the_categories_it_renders_from():
    rows = [
        _row("recently_played", age_seconds=60),
        _row("liked_songs", age_seconds=60),
        _row("artist_genres", age_seconds=21600 + 1800),
        _row("playlists", age_seconds=30, status="error"),
    ]
    health = health_from_rows(rows, now=NOW)
    dashboard = [entry.source for entry in surface_staleness(health, "dashboard")]
    assert dashboard == ["artist_genres"]
    # ``playlists`` is stale but the dashboard shows no playlists.
    assert "playlists" not in dashboard


def test_an_unmapped_surface_marks_nothing():
    health = health_from_rows(
        [_row("playlists", age_seconds=30, status="error")], now=NOW
    )
    assert surface_staleness(health, "not-a-surface") == []


# ── Rendering the numbers ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("seconds", "label"),
    [
        (900, "every 15 min"),
        (1800, "every 30 min"),
        (21600, "every 6 h"),
        (86400, "every 24 h"),
    ],
)
def test_intervals_read_as_their_schedule(seconds, label):
    assert format_interval(seconds) == label


@pytest.mark.parametrize(
    ("seconds", "label"),
    [(30, "1 min"), (600, "10 min"), (5400, "1.5 h"), (72000, "20 h"), (172800, "2 d")],
)
def test_durations_read_at_their_magnitude(seconds, label):
    assert format_duration(seconds) == label


# ── The manual sync gate ────────────────────────────────────────────────────


class TestManualSyncGate:
    def test_a_run_returns_the_work_result(self):
        gate = ManualSyncGate()
        assert gate.run(lambda: "ok") == (True, "ok")
        assert gate.starts == 1
        assert gate.running is False

    def test_a_second_press_while_a_run_is_in_flight_starts_nothing(self):
        gate = ManualSyncGate()
        calls: list[int] = []
        entered = threading.Event()
        release = threading.Event()

        def work():
            calls.append(1)
            entered.set()
            release.wait(5)
            return "done"

        results: dict[str, tuple] = {}

        def press(name: str) -> None:
            results[name] = gate.run(work)

        leader = threading.Thread(target=press, args=("leader",))
        leader.start()
        assert entered.wait(5), "the leader never entered the work"

        follower = threading.Thread(target=press, args=("follower",))
        follower.start()
        follower.join(5)
        assert results["follower"] == (False, None)

        release.set()
        leader.join(5)
        assert results["leader"] == (True, "done")
        assert len(calls) == 1
        assert gate.starts == 1
        assert gate.running is False

    def test_presses_that_do_not_overlap_each_start_their_own_run(self):
        gate = ManualSyncGate()
        assert gate.run(lambda: 1) == (True, 1)
        assert gate.run(lambda: 2) == (True, 2)
        assert gate.starts == 2

    def test_a_failing_run_releases_the_gate_and_re_raises(self):
        gate = ManualSyncGate()

        def boom():
            raise RuntimeError("spotify said no")

        with pytest.raises(RuntimeError, match="spotify said no"):
            gate.run(boom)
        assert gate.running is False
        assert gate.run(lambda: "recovered") == (True, "recovered")

    def test_acquire_and_release_share_one_gate(self):
        gate = ManualSyncGate()
        assert gate.acquire() is True
        assert gate.running is True
        assert gate.acquire() is False
        gate.release()
        assert gate.running is False


def test_manual_sync_is_guarded_across_processes_too():
    """The in-process gate is not the only guard: the work takes a DB lock.

    Asserted against the function's own source because the lock can only be
    observed against a real database, and this suite must stay offline.  It is
    the one structural claim here: drop ``pg_try_advisory_lock`` and two
    processes (or two workers) ingest at once again.
    """
    source = inspect.getsource(ingest_health.execute_manual_sync)
    assert "pg_try_advisory_lock" in source
    assert "pg_advisory_unlock" in source
