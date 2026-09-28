"""C-14 · Streak calendar: a year heatmap of daily listening, and the streak maths.

Roadmap acceptance (verbatim):

    A year heatmap renders from ``daily_listening``; streak maths has unit tests
    including the year boundary and a local-timezone day edge; the current streak
    is stated in words on the stats home.

The three clauses are the three halves of this module:

* the pure maths in ``spotify_ai.analytics.streak`` — including the year boundary
  (a run that steps 31 Dec → 1 Jan is *one* run) and the local-timezone day edge
  (the same days give a different "current" streak when the local calendar's
  today differs from UTC's date);
* the query and the service method, which read the ``daily_listening``
  materialised view and turn its rows into the heatmap the page renders;
* the stats home (``/insights``), which states the current streak in words.
"""

import asyncio
import re
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics import streak as streak_maths
from spotify_ai.analytics.cache import global_query_cache
from spotify_ai.analytics.schemas import StreakCalendar, StreakCalendarDay
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.analytics.telemetry import global_telemetry
from spotify_ai.analytics.streak import Calendar, streak_sentence
from spotify_ai.db.queries import get_streak_calendar
from spotify_ai.web import pages

# The local-timezone day edge's whole point is that these two disagree: 23:30 UTC
# on 31 Dec is already 1 Jan in Madrid, so "today" — and therefore whether a run
# that ended on 30 Dec is still alive — is a different answer in each zone.
_UTC_LATE_DECEMBER = datetime(2025, 12, 31, 23, 30, tzinfo=dt_timezone.utc)


def _asyncio_run(coro):
    """Synchronous helper — one event loop per test, as the suite's convention."""
    return asyncio.run(coro)


@contextmanager
def _quiet_telemetry():
    """Put the process-wide telemetry counters back afterwards.

    ``record_db_query`` counts a round trip over 200 ms as slow and
    ``slow_queries_count`` is never reset by any fixture, so a live probe that
    happens to take a little longer would decide another module's assertion
    (``test_telemetry_slow_query_detected``) from a test that never asked about
    telemetry at all.
    """
    counters = global_telemetry.db
    snapshot = (
        counters.total_queries,
        counters.total_duration_ms,
        counters.slow_queries_count,
    )
    try:
        yield
    finally:
        (
            counters.total_queries,
            counters.total_duration_ms,
            counters.slow_queries_count,
        ) = snapshot


def _reset_cache() -> None:
    """Drop the process-wide query cache so a test cannot be served another's rows."""
    global_query_cache.clear()
    global_query_cache.hits = 0
    global_query_cache.misses = 0


# ===========================================================================
# 1. The pure streak maths: the year boundary
# ===========================================================================


class TestYearBoundary:
    """A run does not stop at 31 December — the calendar does, the streak does not."""

    def test_a_run_that_steps_the_year_boundary_is_one_streak(self) -> None:
        days = [date(2025, 12, 30), date(2025, 12, 31), date(2026, 1, 1)]
        summary = streak_maths.compute_streaks(days, today=date(2026, 1, 1))

        assert summary.current.days == 3
        assert summary.longest.days == 3
        assert summary.current.start == date(2025, 12, 30)
        assert summary.current.end == date(2026, 1, 1)
        assert summary.longest.start == date(2025, 12, 30)
        assert summary.listened_days == 3

    def test_a_gap_on_31_december_splits_the_run(self) -> None:
        """The boundary is not special: a missing 31 Dec is a missing day like any other."""
        days = [date(2025, 12, 30), date(2026, 1, 1)]
        summary = streak_maths.compute_streaks(days, today=date(2026, 1, 1))

        assert summary.longest.days == 1
        assert summary.current.days == 1
        assert summary.current.start == date(2026, 1, 1)

    def test_a_longest_run_spanning_the_boundary_beats_shorter_ones(self) -> None:
        days = [
            date(2025, 3, 1),
            date(2025, 3, 2),
            date(2025, 12, 29),
            date(2025, 12, 30),
            date(2025, 12, 31),
            date(2026, 1, 1),
            date(2026, 1, 2),
        ]
        summary = streak_maths.compute_streaks(days, today=date(2026, 1, 2))

        assert summary.longest.days == 5
        assert summary.longest.start == date(2025, 12, 29)
        assert summary.longest.end == date(2026, 1, 2)
        assert summary.current.days == 5


# ===========================================================================
# 2. The pure streak maths: the local-timezone day edge
# ===========================================================================


class TestLocalTimezoneDayEdge:
    """Near midnight the local date and the UTC date disagree, and it matters."""

    def test_local_today_follows_the_zone_not_utc(self) -> None:
        assert streak_maths.local_today("UTC", now=_UTC_LATE_DECEMBER) == date(
            2025, 12, 31
        )
        assert streak_maths.local_today(
            "Europe/Madrid", now=_UTC_LATE_DECEMBER
        ) == date(2026, 1, 1)

    def test_the_same_days_are_stale_or_alive_depending_on_the_zone(self) -> None:
        """The edge case the acceptance criterion names, end to end.

        At 23:30 UTC on 31 Dec the owner's last listening day is 30 Dec.
        Read in UTC, that is *yesterday*, so the run is still alive; read in
        Madrid it is two days back, so it has ended and the current streak is 0.
        """
        days = [date(2025, 12, 30)]

        in_utc = streak_maths.compute_streaks(
            days, today=streak_maths.local_today("UTC", now=_UTC_LATE_DECEMBER)
        )
        in_madrid = streak_maths.compute_streaks(
            days,
            today=streak_maths.local_today("Europe/Madrid", now=_UTC_LATE_DECEMBER),
        )

        assert in_utc.current.days == 1
        assert in_utc.current.end == date(2025, 12, 30)
        assert in_madrid.current.days == 0
        assert in_madrid.current.start is None
        # The run is still the longest one either way — only "current" is a
        # question about now.
        assert in_madrid.longest.days == 1

    def test_a_streak_ending_yesterday_is_still_current(self) -> None:
        """Today has not finished, so it cannot have broken anything."""
        days = [date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)]
        summary = streak_maths.compute_streaks(days, today=date(2026, 6, 4))

        assert summary.current.days == 3
        assert summary.current.end == date(2026, 6, 3)

    def test_a_streak_ending_two_days_ago_is_not_current(self) -> None:
        days = [date(2026, 6, 1), date(2026, 6, 2)]
        summary = streak_maths.compute_streaks(days, today=date(2026, 6, 4))

        assert summary.current.days == 0
        assert summary.current.start is None
        assert summary.current.end is None
        assert summary.longest.days == 2
        assert summary.longest.end == date(2026, 6, 2)

    def test_an_unknown_zone_falls_back_instead_of_raising(self) -> None:
        assert streak_maths.local_today(
            "Invalid/Nonexistent_Timezone", now=_UTC_LATE_DECEMBER
        ) == streak_maths.local_today(None, now=_UTC_LATE_DECEMBER)

    def test_a_naive_now_is_read_as_utc(self) -> None:
        assert streak_maths.local_today(
            "UTC", now=datetime(2025, 12, 31, 23, 30)
        ) == date(2025, 12, 31)


# ===========================================================================
# 3. The rest of the maths
# ===========================================================================


class TestComputeStreaks:
    def test_no_days_at_all(self) -> None:
        summary = streak_maths.compute_streaks([], today=date(2026, 1, 1))

        assert summary.current.days == 0
        assert summary.longest.days == 0
        assert summary.last_listened is None
        assert summary.listened_days == 0

    def test_duplicates_and_disorder_do_not_change_the_answer(self) -> None:
        days = [date(2026, 2, 3), date(2026, 2, 1), date(2026, 2, 2), date(2026, 2, 2)]
        summary = streak_maths.compute_streaks(days, today=date(2026, 2, 3))

        assert summary.current.days == 3
        assert summary.longest.days == 3
        assert summary.listened_days == 3
        assert summary.last_listened == date(2026, 2, 3)

    def test_the_longest_run_wins_even_when_it_is_not_the_current_one(self) -> None:
        days = [date(2026, 1, d) for d in range(1, 11)] + [
            date(2026, 2, 1),
            date(2026, 2, 2),
        ]
        summary = streak_maths.compute_streaks(days, today=date(2026, 2, 2))

        assert summary.longest.days == 10
        assert summary.longest.start == date(2026, 1, 1)
        assert summary.current.days == 2

    def test_a_tie_in_length_is_broken_by_recency(self) -> None:
        days = [date(2026, 1, 1), date(2026, 1, 2), date(2026, 3, 1), date(2026, 3, 2)]
        summary = streak_maths.compute_streaks(days, today=date(2026, 3, 2))

        assert summary.longest.days == 2
        assert summary.longest.start == date(2026, 3, 1)

    @given(
        days=st.lists(
            st.dates(min_value=date(2000, 1, 1), max_value=date(2030, 12, 31)),
            max_size=40,
        ),
        today=st.dates(min_value=date(2000, 1, 1), max_value=date(2031, 1, 31)),
    )
    @settings(max_examples=50)
    def test_the_invariants_hold_for_any_set_of_days(
        self, days: list[date], today: date
    ) -> None:
        summary = streak_maths.compute_streaks(days, today=today)

        assert summary.listened_days == len(set(days))
        assert 0 <= summary.current.days <= summary.longest.days
        assert summary.longest.days <= summary.listened_days
        if days:
            assert summary.last_listened == max(days)
        else:
            assert summary.last_listened is None
        for run in (summary.current, summary.longest):
            if run.days:
                assert run.start is not None and run.end is not None
                assert run.start <= run.end
                assert (run.end - run.start).days + 1 == run.days
            else:
                assert run.start is None and run.end is None

    @given(
        days=st.lists(
            st.dates(min_value=date(2000, 1, 1), max_value=date(2030, 12, 31)),
            max_size=20,
        )
    )
    @settings(max_examples=50)
    def test_the_answer_does_not_depend_on_the_input_order(
        self, days: list[date]
    ) -> None:
        today = date(2030, 12, 31)
        straight = streak_maths.compute_streaks(days, today=today)
        shuffled = streak_maths.compute_streaks(
            list(reversed(days)) + days, today=today
        )
        assert straight == shuffled


class TestHeatLevel:
    def test_no_plays_is_level_zero(self) -> None:
        assert streak_maths.heat_level(0, 100) == 0

    def test_the_busiest_day_is_the_brightest_cell(self) -> None:
        assert streak_maths.heat_level(100, 100) == 4
        assert streak_maths.heat_level(300, 100) == 4  # defensive: never above 4

    def test_any_day_with_plays_is_visible(self) -> None:
        for plays in (1, 2, 5, 99):
            assert streak_maths.heat_level(plays, 100) >= 1

    def test_an_empty_window_makes_everything_zero(self) -> None:
        assert streak_maths.heat_level(5, 0) == 0

    @given(
        plays=st.integers(min_value=0, max_value=10_000),
        busiest=st.integers(min_value=1, max_value=10_000),
    )
    @settings(max_examples=50)
    def test_the_level_never_leaves_its_range_and_never_falls_with_plays(
        self, plays: int, busiest: int
    ) -> None:
        level = streak_maths.heat_level(plays, busiest)
        assert 0 <= level <= 4
        assert streak_maths.heat_level(plays + 1, busiest) >= level


class TestBuildCalendar:
    def test_every_day_of_the_window_gets_a_cell_including_the_gaps(self) -> None:
        calendar = streak_maths.build_calendar(
            {date(2026, 3, 1): 7},
            {date(2026, 3, 1): 1.5},
            start=date(2026, 2, 26),
            end=date(2026, 3, 5),
        )

        assert isinstance(calendar, Calendar)
        assert len(calendar.cells) == 8
        assert [cell.day for cell in calendar.cells] == sorted(
            cell.day for cell in calendar.cells
        )
        assert calendar.cells[0].day == date(2026, 2, 26)
        assert calendar.cells[-1].day == date(2026, 3, 5)

        hot = [cell for cell in calendar.cells if cell.plays][0]
        assert hot.day == date(2026, 3, 1)
        assert hot.plays == 7
        assert hot.hours == 1.5
        assert hot.level == 4
        # The gaps are cells too, at level 0 — that is the whole point of a heatmap.
        assert [cell.level for cell in calendar.cells if not cell.plays] == [0] * 7

    def test_the_grid_is_monday_first_and_covers_the_last_week(self) -> None:
        # 2026-02-26 is a Thursday, so the first column needs three blanks.
        calendar = streak_maths.build_calendar(
            {}, start=date(2026, 2, 26), end=date(2026, 3, 5)
        )

        assert calendar.leading_blanks == 3
        assert calendar.start.weekday() == 3
        assert calendar.weeks == 2

    def test_a_single_day_window_is_one_week(self) -> None:
        calendar = streak_maths.build_calendar(
            {}, start=date(2026, 3, 5), end=date(2026, 3, 5)
        )
        assert calendar.weeks == 1
        assert calendar.leading_blanks == 3  # Thursday

    def test_an_inverted_window_is_an_error_not_a_silent_blank(self) -> None:
        with pytest.raises(ValueError):
            streak_maths.build_calendar(
                {}, start=date(2026, 3, 5), end=date(2026, 3, 1)
            )

    @given(
        start=st.dates(min_value=date(2000, 1, 1), max_value=date(2030, 1, 1)),
        span=st.integers(min_value=0, max_value=800),
    )
    @settings(max_examples=50)
    def test_a_window_always_yields_one_cell_per_day(
        self, start: date, span: int
    ) -> None:
        end = start + timedelta(days=span)
        calendar = streak_maths.build_calendar({}, start=start, end=end)

        assert len(calendar.cells) == span + 1
        assert calendar.leading_blanks == start.weekday()
        # The grid must reach the end day, whatever weekday it falls on.
        assert ((end - (start - timedelta(days=start.weekday()))).days // 7) + 1 == (
            calendar.weeks
        )


class TestStreakSentence:
    def test_the_number_in_the_sentence_is_the_current_streak(self) -> None:
        for days in (1, 2, 12, 365):
            sentence = streak_maths.streak_sentence(days)
            found = re.search(r"(\d+) day", sentence)
            assert found is not None
            assert int(found.group(1)) == days

    def test_a_single_day_is_singular(self) -> None:
        assert streak_maths.streak_sentence(1).endswith("is 1 day")

    def test_no_streak_says_so_in_words(self) -> None:
        assert "No current listening streak" in streak_maths.streak_sentence(0)


# ===========================================================================
# 4. The query: the heatmap's source is daily_listening
# ===========================================================================


class TestStreakCalendarQuery:
    def test_the_rows_come_from_the_daily_listening_matview(self) -> None:
        stmt = get_streak_calendar(days=365)
        sql = str(stmt)

        # The rows come from the materialised daily aggregate.  The only mention
        # of the raw partitioned table is the fallback anchor scalar (KI-006),
        # which is a subquery, not the row source — and the predicate filters on
        # the matview's own ``day`` column.
        assert re.search(r"FROM\s+daily_listening", sql)
        anchor = "(SELECT MAX(CAST(anchor_play.ts AS DATE)) FROM listening_history anchor_play)"
        # Both mentions of the raw table are that scalar — never a row source.
        assert sql.count("FROM listening_history") == 2
        assert sql.count(anchor) == 2
        assert "WHERE day >=" in sql
        assert "lh." not in sql
        assert "AS listen_date" in sql
        assert "AS total_plays" in sql
        # The window ends at the data, never at the wall clock (KI-006).
        assert "CURRENT_DATE" not in sql
        assert "NOW()" not in sql

    def test_the_window_is_bound_not_interpolated(self) -> None:
        stmt = get_streak_calendar(days=90)
        assert ":days" in str(stmt)
        assert stmt._bindparams["days"].value == 90

    def test_the_default_window_is_a_year(self) -> None:
        assert get_streak_calendar()._bindparams["days"].value == 365

    @given(days=st.integers(min_value=1, max_value=3650))
    @settings(max_examples=50)
    def test_the_window_length_is_always_a_bound_parameter(self, days: int) -> None:
        stmt = get_streak_calendar(days=days)
        assert stmt._bindparams["days"].value == days
        assert "daily_listening" in str(stmt)
        assert "CAST(:data_anchor AS DATE)" in str(stmt)


# ===========================================================================
# 5. The service: rows in, heatmap out
# ===========================================================================


def _session_returning(rows: list[tuple], columns: list[str]) -> MagicMock:
    """An ``AsyncSession`` stand-in whose one query returns *rows*."""
    session = MagicMock(spec=AsyncSession)
    result = MagicMock()
    result.keys.return_value = columns
    result.fetchall.return_value = rows
    session.execute = AsyncMock(return_value=result)
    return session


_CALENDAR_COLUMNS = ["listen_date", "total_plays", "total_hours"]


class TestStreakCalendarService:
    def setup_method(self) -> None:
        _reset_cache()

    def test_rows_become_cells_and_streaks(self) -> None:
        rows = [
            (date(2026, 3, 1), 10, 0.5),
            (date(2026, 3, 2), 40, 2.0),
            (date(2026, 3, 3), 20, 1.0),
        ]
        service = AnalyticsService(
            _session_returning(rows, _CALENDAR_COLUMNS),
            data_anchor_date=date(2026, 3, 3),
        )
        calendar = _asyncio_run(service.streak_calendar())

        assert isinstance(calendar, StreakCalendar)
        assert calendar.window_end == date(2026, 3, 3)
        assert calendar.window_start == date(2026, 3, 3) - timedelta(days=364)
        assert len(calendar.days) == 365
        assert calendar.listened_days == 3
        assert calendar.current_streak_days == 3
        assert calendar.longest_streak_days == 3
        assert calendar.current_streak_start == date(2026, 3, 1)
        assert calendar.current_streak_end == date(2026, 3, 3)

        by_day = {cell.day: cell for cell in calendar.days}
        assert by_day[date(2026, 3, 2)].plays == 40
        assert by_day[date(2026, 3, 2)].hours == 2.0
        assert by_day[date(2026, 3, 2)].level == 4  # the busiest day
        assert by_day[date(2026, 3, 1)].level < 4
        assert by_day[date(2026, 2, 28)].level == 0  # a gap is a cell too

    def test_the_window_ends_at_the_data_not_at_the_wall_clock(self) -> None:
        """KI-006: the dataset stops in the past, so the anchor is the newest play."""
        rows = [(date(2026, 3, 5), 3, 0.1)]
        service = AnalyticsService(_session_returning(rows, _CALENDAR_COLUMNS))
        calendar = _asyncio_run(service.streak_calendar())

        assert calendar.window_end == date(2026, 3, 5)
        assert calendar.window_start == date(2026, 3, 5) - timedelta(days=364)
        assert calendar.window_end != datetime.now(dt_timezone.utc).date()

    def test_a_broken_streak_reports_zero_but_keeps_the_longest(self) -> None:
        rows = [(date(2026, 2, 1) + timedelta(days=n), 5, 0.2) for n in range(10)]
        service = AnalyticsService(_session_returning(rows, _CALENDAR_COLUMNS))
        calendar = _asyncio_run(service.streak_calendar(tz="UTC"))

        # No anchor: "today" is the local date, which is long after the data.
        assert calendar.current_streak_days == 0
        assert calendar.longest_streak_days == 10
        assert calendar.current_streak_start is None
        assert calendar.headline_sentence == "No current listening streak"

    def test_the_sentence_carries_the_current_streak_number(self) -> None:
        rows = [(date(2026, 3, 1) + timedelta(days=n), 5, 0.2) for n in range(4)]
        service = AnalyticsService(
            _session_returning(rows, _CALENDAR_COLUMNS),
            data_anchor_date=date(2026, 3, 4),
        )
        calendar = _asyncio_run(service.streak_calendar())

        assert calendar.current_streak_days == 4
        assert calendar.headline_sentence == "Your current listening streak is 4 days"

    def test_an_empty_window_still_renders_a_whole_year(self) -> None:
        service = AnalyticsService(
            _session_returning([], _CALENDAR_COLUMNS),
            data_anchor_date=date(2026, 3, 3),
        )
        calendar = _asyncio_run(service.streak_calendar())

        assert len(calendar.days) == 365
        assert {cell.level for cell in calendar.days} == {0}
        assert calendar.listened_days == 0
        assert calendar.longest_streak_days == 0
        assert calendar.window_end == date(2026, 3, 3)

    def test_the_configured_timezone_travels_on_the_payload(self) -> None:
        service = AnalyticsService(
            _session_returning([], _CALENDAR_COLUMNS),
            data_anchor_date=date(2026, 3, 3),
        )
        calendar = _asyncio_run(service.streak_calendar(tz="Europe/Madrid"))
        assert calendar.timezone == "Europe/Madrid"

    def test_rows_without_a_readable_date_are_skipped(self) -> None:
        rows = [(None, 9, 1.0), (date(2026, 3, 2), 4, 0.3)]
        service = AnalyticsService(
            _session_returning(rows, _CALENDAR_COLUMNS),
            data_anchor_date=date(2026, 3, 2),
        )
        calendar = _asyncio_run(service.streak_calendar())

        assert calendar.listened_days == 1
        assert [cell.day for cell in calendar.days if cell.plays] == [date(2026, 3, 2)]

    def test_a_second_call_is_served_from_the_cache(self) -> None:
        session = _session_returning([(date(2026, 3, 3), 1, 0.1)], _CALENDAR_COLUMNS)
        service = AnalyticsService(session, data_anchor_date=date(2026, 3, 3))

        first = _asyncio_run(service.streak_calendar())
        second = _asyncio_run(service.streak_calendar())

        assert session.execute.call_count == 1
        assert first is second

    def test_a_shorter_window_is_honoured(self) -> None:
        rows = [(date(2026, 3, 3), 1, 0.1)]
        service = AnalyticsService(
            _session_returning(rows, _CALENDAR_COLUMNS),
            data_anchor_date=date(2026, 3, 3),
        )
        calendar = _asyncio_run(service.streak_calendar(period_days=30))

        assert len(calendar.days) == 30
        assert calendar.window_start == date(2026, 3, 3) - timedelta(days=29)


# ===========================================================================
# 6. The heatmap template
# ===========================================================================


def _calendar(rows: list[tuple[date, int]], *, span: int = 365) -> StreakCalendar:
    """A ``StreakCalendar`` built the way the service builds one."""
    end = max(day for day, _ in rows) if rows else date(2026, 3, 3)
    plays = dict(rows)
    grid = streak_maths.build_calendar(
        plays, {}, start=end - timedelta(days=span - 1), end=end
    )
    summary = streak_maths.compute_streaks(plays, today=end)
    return StreakCalendar(
        window_start=grid.start,
        window_end=grid.end,
        weeks=grid.weeks,
        leading_blanks=grid.leading_blanks,
        days=[
            StreakCalendarDay(
                day=cell.day, plays=cell.plays, hours=cell.hours, level=cell.level
            )
            for cell in grid.cells
        ],
        listened_days=summary.listened_days,
        current_streak_days=summary.current.days,
        longest_streak_days=summary.longest.days,
        current_streak_start=summary.current.start,
        current_streak_end=summary.current.end,
        longest_streak_start=summary.longest.start,
        longest_streak_end=summary.longest.end,
        headline_sentence=streak_maths.streak_sentence(summary.current.days),
        timezone="UTC",
    )


class TestHeatmapRendering:
    def test_the_grid_draws_one_square_per_day_of_the_year(self) -> None:
        rows = [(date(2026, 3, 1) + timedelta(days=n), 10 + n) for n in range(5)]
        calendar = _calendar(rows)
        template = pages.templates.get_template("partials/_streak_calendar.html")
        html = template.render({"streak_calendar": calendar})

        assert 'data-testid="streak-calendar"' in html
        assert f'data-weeks="{calendar.weeks}"' in html
        # Every day of the year is a square: hot days and gaps alike.
        assert html.count("data-date=") == len(calendar.days) == 365
        assert html.count('class="streak-calendar-cell is-blank"') == (
            calendar.leading_blanks
        )
        # The heat is carried by the class, and the busiest day is the brightest.
        assert "level-4" in html
        assert re.search(
            r'<span[^>]*data-date="2026-03-05"[^>]*data-plays="14"[^>]*data-level="4"',
            html,
        ), "the busiest day is not the brightest cell"
        assert re.search(r'data-date="2026-03-01"[^>]*data-level="[1-3]"', html)

    def test_the_current_streak_is_stated_in_words_with_its_number(self) -> None:
        rows = [(date(2026, 3, 1) + timedelta(days=n), 5) for n in range(4)]
        calendar = _calendar(rows)
        template = pages.templates.get_template("partials/_streak_calendar.html")
        html = template.render({"streak_calendar": calendar})

        assert "Your current listening streak is 4 days" in html
        assert 'data-testid="streak-calendar-sentence"' in html
        assert 'data-current-streak="4"' in html
        assert 'data-longest-streak="4"' in html
        assert 'data-listened-days="4"' in html

    def test_an_empty_calendar_renders_nothing_rather_than_an_empty_card(self) -> None:
        template = pages.templates.get_template("partials/_streak_calendar.html")
        assert template.render({"streak_calendar": None}).strip() == ""

    def test_the_panel_adds_no_ad_hoc_colour_or_spacing_literals(self) -> None:
        """The B-1 ratchet must not move for one new panel."""
        source = (
            Path(pages.__file__).parent
            / "templates"
            / "partials"
            / ("_streak_calendar.html")
        )
        text = source.read_text(encoding="utf-8")
        assert re.search(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", text) is None
        assert re.search(r"(?<![\w-])\d+(?:\.\d+)?(?:px|rem|em)(?![\w-])", text) is None


# ===========================================================================
# 7. The stats home states the current streak
# ===========================================================================


class TestStatsHomeSurface:
    def _client(self, calendar: StreakCalendar | None) -> TestClient:
        app = FastAPI()
        app.state.db_available = True
        app.state.session_settings = object()
        app.include_router(pages.router)

        mock_service = MagicMock()
        mock_service.dashboard_summary = AsyncMock(
            return_value=pages._empty_dashboard()
        )
        mock_service.insights_summary = AsyncMock(return_value=pages._empty_insights())
        mock_service.stats_home = AsyncMock(return_value=None)
        mock_service.mood_map = AsyncMock(return_value=None)
        mock_service.listening_clock = AsyncMock(return_value=None)
        mock_service.tempo_breakdown = AsyncMock(return_value=None)
        mock_service.streak_calendar = AsyncMock(return_value=calendar)

        app.dependency_overrides[pages.get_service] = lambda: mock_service
        app.dependency_overrides[pages.get_db] = lambda: MagicMock()
        return TestClient(app)

    def test_the_stats_home_renders_the_year_heatmap(self) -> None:
        rows = [(date(2026, 3, 1) + timedelta(days=n), 5) for n in range(4)]
        calendar = _calendar(rows)
        client = self._client(calendar)
        response = client.get("/insights")

        assert response.status_code == 200
        body = response.text
        assert "Streak Calendar" in body
        assert 'data-testid="streak-calendar-grid"' in body
        assert body.count("data-date=") == 365
        assert 'data-current-streak="4"' in body
        # ...and the current streak is stated in words, not only as a number.
        assert "Your current listening streak is 4 days" in body

    def test_the_heatmap_does_not_follow_the_period_selector(self) -> None:
        """A year is a year: ?period=7d must not shrink the calendar."""
        rows = [(date(2026, 3, 1) + timedelta(days=n), 5) for n in range(4)]
        calendar = _calendar(rows)
        client = self._client(calendar)

        for period in ("7d", "30d", "1y"):
            body = client.get(f"/insights?period={period}").text
            assert body.count("data-date=") == 365, period

    def test_the_sentence_is_the_service_s(self) -> None:
        """The page never re-derives the sentence — it renders what it was given."""
        calendar = _calendar([(date(2026, 3, 1), 1), (date(2026, 3, 2), 1)])
        calendar = calendar.model_copy(
            update={
                "current_streak_days": 7,
                "headline_sentence": streak_maths.streak_sentence(7),
            }
        )
        client = self._client(calendar)
        body = client.get("/insights").text

        assert "Your current listening streak is 7 days" in body
        assert 'data-current-streak="7"' in body

    def test_a_failed_calendar_query_degrades_instead_of_failing_the_page(self) -> None:
        app = FastAPI()
        app.state.db_available = True
        app.state.session_settings = object()
        app.include_router(pages.router)

        mock_service = MagicMock()
        mock_service.dashboard_summary = AsyncMock(
            return_value=pages._empty_dashboard()
        )
        mock_service.insights_summary = AsyncMock(return_value=pages._empty_insights())
        mock_service.stats_home = AsyncMock(return_value=None)
        mock_service.mood_map = AsyncMock(return_value=None)
        mock_service.listening_clock = AsyncMock(return_value=None)
        mock_service.tempo_breakdown = AsyncMock(return_value=None)
        mock_service.streak_calendar = AsyncMock(side_effect=RuntimeError("boom"))

        app.dependency_overrides[pages.get_service] = lambda: mock_service
        app.dependency_overrides[pages.get_db] = lambda: MagicMock()
        response = TestClient(app).get("/insights")

        assert response.status_code == 200
        assert 'data-testid="streak-calendar-grid"' not in response.text

    def test_the_offline_page_does_not_render_the_heatmap(self) -> None:
        app = FastAPI()
        app.state.db_available = False
        app.include_router(pages.router)
        response = TestClient(app).get("/insights")

        assert response.status_code == 200
        assert "Database unavailable" in response.text
        assert 'data-testid="streak-calendar"' not in response.text


# ===========================================================================
# 8. Live database: the heatmap really is daily_listening
# ===========================================================================


@pytest.mark.live
class TestStreakCalendarLiveDatabase:
    """Reads the real ``daily_listening`` through the Cloud SQL proxy."""

    def test_the_calendar_matches_the_matview(self) -> None:
        from sqlalchemy import text

        from spotify_ai.db.session import async_session_factory

        async def probe() -> dict:
            async with async_session_factory() as session:
                service = AnalyticsService(session)
                calendar = await service.streak_calendar()

                newest = (
                    await session.execute(text("SELECT MAX(day) FROM daily_listening"))
                ).scalar()
                total_days = (
                    await session.execute(text("SELECT count(*) FROM daily_listening"))
                ).scalar()
                in_window = (
                    await session.execute(
                        text(
                            "SELECT count(*) FROM daily_listening "
                            "WHERE day >= :start AND day <= :end"
                        ),
                        {"start": calendar.window_start, "end": calendar.window_end},
                    )
                ).scalar()
                # The database's own gaps-and-islands over the same window, so the
                # Python maths can be checked against the SQL it grew out of.
                islands = (
                    "WITH d AS (SELECT day FROM daily_listening "
                    "WHERE day >= :start AND day <= :end), "
                    "i AS (SELECT day, day - "
                    "(ROW_NUMBER() OVER (ORDER BY day))::int AS grp FROM d), "
                    "runs AS (SELECT grp, count(*) AS c, max(day) AS last_day "
                    "FROM i GROUP BY grp) "
                    "SELECT COALESCE(max(c), 0) AS longest, "
                    "COALESCE((SELECT c FROM runs ORDER BY last_day DESC LIMIT 1), 0) "
                    "AS current FROM runs"
                )
                run_row = (
                    await session.execute(
                        text(islands),
                        {"start": calendar.window_start, "end": calendar.window_end},
                    )
                ).one()
            return {
                "calendar": calendar,
                "newest": newest,
                "total_days": total_days,
                "in_window": in_window,
                "sql_longest": int(run_row[0]),
                "sql_current": int(run_row[1]),
            }

        with _quiet_telemetry():
            try:
                facts = _asyncio_run(probe())
            except Exception as exc:  # noqa: BLE001
                pytest.skip(f"Live database unreachable: {exc}")

        calendar = facts["calendar"]
        assert facts["total_days"] > 0, (
            "daily_listening is empty — refresh the matviews"
        )
        assert calendar.window_end == facts["newest"]
        assert len(calendar.days) == 365
        # The days the calendar marks as hot are exactly the matview's days in
        # the window: one row per listening day, no more and no fewer.
        assert calendar.listened_days == facts["in_window"]
        assert sum(1 for cell in calendar.days if cell.plays > 0) == facts["in_window"]
        assert 0 <= calendar.current_streak_days <= calendar.longest_streak_days
        assert calendar.headline_sentence
        # The Python streak maths agrees with the database's own gaps-and-islands
        # over the same rows, so the heatmap and the sentence cannot drift apart.
        assert calendar.longest_streak_days == facts["sql_longest"]
        assert calendar.current_streak_days == facts["sql_current"]

    def test_the_page_renders_a_real_year(self) -> None:
        from spotify_ai.db.session import async_session_factory

        async def probe() -> StreakCalendar:
            async with async_session_factory() as session:
                return await AnalyticsService(session).streak_calendar()

        with _quiet_telemetry():
            try:
                calendar = _asyncio_run(probe())
            except Exception as exc:  # noqa: BLE001
                pytest.skip(f"Live database unreachable: {exc}")

        template = pages.templates.get_template("partials/_streak_calendar.html")
        html = template.render({"streak_calendar": calendar})

        assert html.count("data-date=") == 365
        assert calendar.headline_sentence in html
        assert str(calendar.current_streak_days) in html

    def test_the_stats_home_draws_the_heatmap_from_the_live_database(self) -> None:
        """The acceptance criterion end to end: page → service → ``daily_listening``."""
        import socket

        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
        from sqlalchemy.pool import NullPool

        from spotify_ai.config.settings import Settings, dsn_for

        try:
            socket.create_connection(("127.0.0.1", 5432), timeout=5).close()
        except OSError as exc:  # noqa: BLE001
            pytest.skip(f"Cloud SQL proxy not listening: {exc}")

        app = FastAPI()
        app.state.db_available = True
        app.state.session_settings = object()
        app.include_router(pages.router)

        async def real_service():
            # A private engine with ``NullPool``: the shared factory's pooled
            # connections belong to the loop a previous ``asyncio.run`` closed,
            # and this request runs in the TestClient's own loop.
            dsn = dsn_for(Settings(), async_driver=True)
            engine = create_async_engine(dsn, poolclass=NullPool)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            try:
                async with factory() as session:
                    yield AnalyticsService(session)
            finally:
                await engine.dispose()

        db = MagicMock()
        db.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=lambda: None))
        app.dependency_overrides[pages.get_service] = real_service
        app.dependency_overrides[pages.get_db] = lambda: db

        with _quiet_telemetry():
            response = TestClient(app).get("/insights")

        assert response.status_code == 200
        body = response.text
        assert "Streak Calendar" in body
        assert 'data-testid="streak-calendar-grid"' in body
        # A year of squares, drawn from the matview's one-row-per-day rows.
        assert body.count("data-date=") == 365
        # The current streak is stated in words on the stats home, and the number
        # inside the sentence is the number the panel prints beside it.
        current = int(re.search(r'data-current-streak="(\d+)"', body).group(1))
        sentence = re.search(
            r'data-testid="streak-calendar-sentence"[^>]*>([^<]*)', body
        ).group(1)
        assert sentence.strip() == streak_sentence(current)
        assert re.search(
            rf'data-testid="streak-calendar-current"[^>]*>{current}<', body
        ), "the sentence and the figure beside it disagree"
