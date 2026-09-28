"""Comprehensive test suite for AnalyticsService.

Covers all 14 public methods, cache behaviour, error handling, type checks,
and edge cases for coercions and data anchors.
"""

import asyncio
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.cache import global_query_cache
from spotify_ai.analytics.schemas import (
    DashboardSummary,
    DailyTrend,
    DayOfWeekBreakdown,
    GenreDistribution,
    HistoryExportRow,
    HourlyPattern,
    InsightsSummary,
    ListeningStats,
    ListeningStreak,
    MonthlyTrend,
    PlatformUsageItem,
    SearchResult,
    TopArtistResponse,
    TopTrackResponse,
    TotalStats,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.analytics.telemetry import global_telemetry

# NOTE: the session builder is a plain helper, not a conftest fixture: these
# tests call it directly with arguments, which pytest 9 rejects for fixtures.


# =============================================================================
# Helpers
# =============================================================================


def _reset() -> None:
    """Reset the service singleton and the query cache.  Call in ``setup_method``.

    Clearing the cache matters as much as dropping the singleton: the cache is
    process-wide, so without this a test that ran earlier serves its rows to a
    later test and the later test's ``execute.call_count`` assertion sees zero
    round trips.  (This used to call the ``reset_analytics_state`` fixture
    directly, which pytest 9 rejects.)
    """
    AnalyticsService._instance = None
    global_query_cache.clear()
    # ``clear()`` drops the entries but keeps the hit/miss counters, and the
    # cache-hit tests assert on exact counts, so zero them here too.
    global_query_cache.hits = 0
    global_query_cache.misses = 0


def _make_fetchall_result(columns: list[str], rows: list[tuple[Any, ...]]) -> MagicMock:
    """Create a result mock suitable for ``_fetch_all``."""
    r = MagicMock()
    r.keys.return_value = columns
    r.fetchall.return_value = rows
    return r


def _make_fetchone_result(columns: list[str], row: tuple[Any, ...] | None) -> MagicMock:
    """Create a result mock suitable for ``_fetch_one``."""
    r = MagicMock()
    r.keys.return_value = columns
    r.one_or_none.return_value = row
    return r


def make_mock_session(
    columns: list[str], fetchall_rows: list[tuple[Any, ...]] | None = None
):
    """Build a MagicMock AsyncSession whose ``execute`` yields *fetchall_rows*.

    Every query in these tests goes through ``AnalyticsService._fetch_all``, so
    the result mock only needs ``keys()`` and ``fetchall()``; ``execute`` stays
    an ``AsyncMock`` so ``session.execute.call_count`` records the round trips.
    """
    session = MagicMock(spec=AsyncSession)
    session.execute = AsyncMock(
        return_value=_make_fetchall_result(columns, fetchall_rows or [])
    )
    return session


def _asyncio_run(coro):
    """Synchronous helper until we adopt full pytest-asyncio."""
    return asyncio.run(coro)


# =============================================================================
# TypeError guard
# =============================================================================


class TestTypeErrorOnNonAsyncSession:
    def test_raises_typeerror_for_plain_object(self) -> None:
        with pytest.raises(TypeError, match="Expected AsyncSession"):
            AnalyticsService(object())  # type: ignore[arg-type]

    def test_raises_typeerror_for_none(self) -> None:
        with pytest.raises(TypeError, match="Expected AsyncSession"):
            AnalyticsService(None)  # type: ignore[arg-type]

    def test_accepts_async_session(self) -> None:
        session = MagicMock(spec=AsyncSession)
        svc = AnalyticsService(session)
        assert svc._session is session


# =============================================================================
# _coerce_float / _coerce_int  (static helpers)
# =============================================================================


class TestCoerceHelpers:
    def test_coerce_float_none_returns_zero(self) -> None:
        assert AnalyticsService._coerce_float(None) == 0.0

    def test_coerce_float_decimal(self) -> None:
        assert AnalyticsService._coerce_float(Decimal("12.345")) == 12.345

    def test_coerce_float_int(self) -> None:
        assert AnalyticsService._coerce_float(42) == 42.0

    def test_coerce_float_str_raises(self) -> None:
        with pytest.raises(ValueError):
            AnalyticsService._coerce_float("abc")

    def test_coerce_int_none_returns_zero(self) -> None:
        assert AnalyticsService._coerce_int(None) == 0

    def test_coerce_int_normal(self) -> None:
        assert AnalyticsService._coerce_int(99) == 99

    def test_coerce_int_float_truncates(self) -> None:
        assert AnalyticsService._coerce_int(3.7) == 3


# =============================================================================
# top_artists
# =============================================================================


class TestTopArtists:
    def setup_method(self) -> None:
        _reset()

    def test_returns_top_artists(self) -> None:
        columns = ["name", "plays", "hours", "genre_hint"]
        rows = [
            ("Artist A", 100, 5.5, "rock,pop"),
            ("Artist B", 50, 2.0, None),
        ]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.top_artists(period_days=30, limit=10))

        assert len(result) == 2
        assert isinstance(result[0], TopArtistResponse)
        assert result[0].name == "Artist A"
        assert result[0].plays == 100
        assert result[0].hours == 5.5
        assert result[0].genre_hint == "rock,pop"
        assert result[1].genre_hint is None
        assert session.execute.call_count == 1

    def test_empty_returns_empty_list(self) -> None:
        session = make_mock_session(
            ["name", "plays", "hours", "genre_hint"], fetchall_rows=[]
        )
        svc = AnalyticsService(session)
        result = _asyncio_run(svc.top_artists())
        assert result == []
        assert session.execute.call_count == 1

    def test_none_plays_and_hours_coerced(self) -> None:
        columns = ["name", "plays", "hours", "genre_hint"]
        rows = [("Artist X", None, None, None)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.top_artists())

        assert result[0].plays == 0
        assert result[0].hours == 0.0
        assert result[0].genre_hint is None

    def test_decimal_values_coerced(self) -> None:
        columns = ["name", "plays", "hours", "genre_hint"]
        rows = [("A", Decimal("100"), Decimal("3.33"), "rock")]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.top_artists())

        assert result[0].plays == 100
        assert result[0].hours == 3.33

    def test_cache_hit_skips_db(self) -> None:
        columns = ["name", "plays", "hours", "genre_hint"]
        rows = [("A", 10, 1.0, None)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        _asyncio_run(svc.top_artists(period_days=30, limit=10))
        assert session.execute.call_count == 1
        assert global_query_cache.misses == 1

        result = _asyncio_run(svc.top_artists(period_days=30, limit=10))
        assert session.execute.call_count == 1  # no additional DB call
        assert result[0].name == "A"
        assert global_query_cache.hits == 1

    def test_different_params_different_cache_keys(self) -> None:
        columns = ["name", "plays", "hours", "genre_hint"]
        rows = [("A", 1, 0.1, None)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        _asyncio_run(svc.top_artists(period_days=30, limit=10))
        assert session.execute.call_count == 1

        _asyncio_run(svc.top_artists(period_days=7, limit=5))
        assert session.execute.call_count == 2

    def test_data_anchor_changes_cache_key(self) -> None:
        columns = ["name", "plays", "hours", "genre_hint"]
        rows = [("A", 10, 1.0, None)]

        session1 = make_mock_session(columns, fetchall_rows=rows)
        session2 = make_mock_session(columns, fetchall_rows=rows)

        svc1 = AnalyticsService(session1, data_anchor_date=date(2026, 3, 31))
        svc2 = AnalyticsService(session2, data_anchor_date=date(2026, 6, 30))

        _asyncio_run(svc1.top_artists(period_days=30))
        _asyncio_run(svc2.top_artists(period_days=30))

        # Different anchors produce different cache keys; both sessions used.
        assert session1.execute.call_count == 1
        assert session2.execute.call_count == 1


# =============================================================================
# top_tracks
# =============================================================================


class TestTopTracks:
    def setup_method(self) -> None:
        _reset()

    def test_returns_top_tracks(self) -> None:
        columns = ["name", "artist_name", "plays", "hours"]
        rows = [
            ("Track One", "Artist X", 200, 10.0),
            ("Track Two", "Artist Y", 150, 7.5),
        ]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.top_tracks(period_days=30, limit=10))

        assert len(result) == 2
        assert isinstance(result[0], TopTrackResponse)
        assert result[0].name == "Track One"
        assert result[0].artist_name == "Artist X"
        assert result[0].plays == 200
        assert result[0].hours == 10.0
        assert session.execute.call_count == 1

    def test_empty_returns_empty_list(self) -> None:
        session = make_mock_session(
            ["name", "artist_name", "plays", "hours"], fetchall_rows=[]
        )
        svc = AnalyticsService(session)
        result = _asyncio_run(svc.top_tracks())
        assert result == []

    def test_none_values_coerced(self) -> None:
        columns = ["name", "artist_name", "plays", "hours"]
        rows = [("T", "A", None, None)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.top_tracks())

        assert result[0].plays == 0
        assert result[0].hours == 0.0

    def test_cache_hit_skips_db(self) -> None:
        columns = ["name", "artist_name", "plays", "hours"]
        rows = [("T", "A", 1, 0.1)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        _asyncio_run(svc.top_tracks(period_days=30, limit=10))
        assert session.execute.call_count == 1

        _asyncio_run(svc.top_tracks(period_days=30, limit=10))
        assert session.execute.call_count == 1
        assert global_query_cache.hits == 1


# =============================================================================
# listening_stats
# =============================================================================


class TestListeningStats:
    def setup_method(self) -> None:
        _reset()

    def test_returns_listening_stats(self) -> None:
        daily_columns = ["listen_date", "total_plays", "total_hours"]
        daily_rows = [
            ("2026-01-01", 50, 2.0),
            ("2026-01-02", 30, 1.5),
        ]
        unique_columns = ["unique_artists", "unique_tracks"]
        unique_row = (10, 25)

        session = MagicMock(spec=AsyncSession)
        daily_result = _make_fetchall_result(daily_columns, daily_rows)
        unique_result = _make_fetchone_result(unique_columns, unique_row)
        session.execute = AsyncMock(side_effect=[daily_result, unique_result])

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.listening_stats("2026-01-01", "2026-01-02"))

        assert isinstance(result, ListeningStats)
        assert result.total_plays == 80  # 50 + 30
        assert result.total_hours == 3.5  # 2.0 + 1.5
        assert result.unique_artists == 10
        assert result.unique_tracks == 25
        assert result.period.from_date == date(2026, 1, 1)
        assert result.period.to_date == date(2026, 1, 2)
        assert session.execute.call_count == 2

    def test_unique_row_none_returns_zeros(self) -> None:
        daily_columns = ["listen_date", "total_plays", "total_hours"]
        daily_rows = [("2026-01-01", 10, 0.5)]
        unique_columns = ["unique_artists", "unique_tracks"]

        session = MagicMock(spec=AsyncSession)
        daily_result = _make_fetchall_result(daily_columns, daily_rows)
        unique_result = _make_fetchone_result(unique_columns, None)
        session.execute = AsyncMock(side_effect=[daily_result, unique_result])

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.listening_stats("2026-01-01", "2026-01-01"))

        assert result.total_plays == 10
        assert result.unique_artists == 0
        assert result.unique_tracks == 0

    def test_accepts_date_objects(self) -> None:
        daily_columns = ["listen_date", "total_plays", "total_hours"]
        daily_rows = [("2026-03-15", 5, 0.2)]
        unique_columns = ["unique_artists", "unique_tracks"]
        unique_row = (1, 1)

        session = MagicMock(spec=AsyncSession)
        daily_result = _make_fetchall_result(daily_columns, daily_rows)
        unique_result = _make_fetchone_result(unique_columns, unique_row)
        session.execute = AsyncMock(side_effect=[daily_result, unique_result])

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.listening_stats(date(2026, 3, 15), date(2026, 3, 15)))

        assert result.period.from_date == date(2026, 3, 15)
        assert result.period.to_date == date(2026, 3, 15)

    def test_empty_daily_rows_sums_to_zero(self) -> None:
        daily_columns = ["listen_date", "total_plays", "total_hours"]
        unique_columns = ["unique_artists", "unique_tracks"]

        session = MagicMock(spec=AsyncSession)
        daily_result = _make_fetchall_result(daily_columns, [])
        unique_result = _make_fetchone_result(unique_columns, (0, 0))
        session.execute = AsyncMock(side_effect=[daily_result, unique_result])

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.listening_stats("2026-01-01", "2026-01-07"))

        assert result.total_plays == 0
        assert result.total_hours == 0.0

    def test_cache_hit_skips_db(self) -> None:
        daily_columns = ["listen_date", "total_plays", "total_hours"]
        daily_rows = [("2026-01-01", 10, 0.5)]
        unique_columns = ["unique_artists", "unique_tracks"]
        unique_row = (3, 5)

        session = MagicMock(spec=AsyncSession)
        daily_result = _make_fetchall_result(daily_columns, daily_rows)
        unique_result = _make_fetchone_result(unique_columns, unique_row)
        session.execute = AsyncMock(side_effect=[daily_result, unique_result])

        svc = AnalyticsService(session)
        _asyncio_run(svc.listening_stats("2026-01-01", "2026-01-01"))
        assert session.execute.call_count == 2

        _asyncio_run(svc.listening_stats("2026-01-01", "2026-01-01"))
        assert session.execute.call_count == 2  # cached
        assert global_query_cache.hits == 1


# =============================================================================
# genre_distribution
# =============================================================================


class TestGenreDistribution:
    def setup_method(self) -> None:
        _reset()

    def test_returns_genre_distribution_with_percentages(self) -> None:
        columns = ["genre", "plays"]
        rows = [("rock", 60), ("pop", 40)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.genre_distribution(period_days=30))

        assert len(result) == 2
        assert isinstance(result[0], GenreDistribution)
        assert result[0].genre == "rock"
        assert result[0].plays == 60
        assert result[0].percentage == 60.0  # 60 / 100 * 100
        assert result[1].genre == "pop"
        assert result[1].percentage == 40.0

    def test_empty_rows_returns_empty_list_no_zero_division(self) -> None:
        columns = ["genre", "plays"]
        session = make_mock_session(columns, fetchall_rows=[])
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.genre_distribution())
        assert result == []
        assert session.execute.call_count == 1

    def test_single_genre_one_hundred_percent(self) -> None:
        columns = ["genre", "plays"]
        rows = [("jazz", 42)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.genre_distribution())
        assert result[0].percentage == 100.0

    def test_cache_hit_skips_db(self) -> None:
        columns = ["genre", "plays"]
        rows = [("rock", 10)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        _asyncio_run(svc.genre_distribution(period_days=30))
        assert session.execute.call_count == 1

        _asyncio_run(svc.genre_distribution(period_days=30))
        assert session.execute.call_count == 1
        assert global_query_cache.hits == 1


# =============================================================================
# hourly_patterns
# =============================================================================


class TestHourlyPatterns:
    def setup_method(self) -> None:
        _reset()

    def test_returns_hourly_patterns(self) -> None:
        columns = ["hour", "plays", "avg_duration_seconds"]
        rows = [
            (0, 100, 180.0),
            (12, 500, 210.5),
            (23, 50, 195.0),
        ]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.hourly_patterns())

        assert len(result) == 3
        assert isinstance(result[0], HourlyPattern)
        assert result[0].hour == 0
        assert result[0].plays == 100
        assert result[0].avg_duration_seconds == 180.0
        assert result[1].avg_duration_seconds == 210.5

    def test_none_avg_duration_stays_none(self) -> None:
        columns = ["hour", "plays", "avg_duration_seconds"]
        rows = [(8, 75, None)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.hourly_patterns())
        assert result[0].avg_duration_seconds is None

    def test_missing_avg_duration_key_stays_none(self) -> None:
        """Row with only hour and plays — .get() returns None for missing key."""
        columns = ["hour", "plays", "avg_duration_seconds"]
        rows = [(9, 20, None)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.hourly_patterns())
        assert result[0].avg_duration_seconds is None

    def test_cache_hit_skips_db(self) -> None:
        columns = ["hour", "plays", "avg_duration_seconds"]
        rows = [(0, 10, 60.0)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        _asyncio_run(svc.hourly_patterns())
        assert session.execute.call_count == 1

        _asyncio_run(svc.hourly_patterns())
        assert session.execute.call_count == 1
        assert global_query_cache.hits == 1


# =============================================================================
# daily_trend
# =============================================================================


class TestDailyTrend:
    def setup_method(self) -> None:
        _reset()

    def test_returns_daily_trend_with_skip_rates(self) -> None:
        trend_columns = ["date", "plays", "hours"]
        trend_rows = [
            ("2026-07-01", 30, 1.5),
            ("2026-07-02", 40, 2.0),
        ]
        skip_columns = ["date", "skip_rate"]
        skip_rows = [
            ("2026-07-01", 0.1),
            ("2026-07-02", 0.05),
        ]

        session = MagicMock(spec=AsyncSession)
        trend_result = _make_fetchall_result(trend_columns, trend_rows)
        skip_result = _make_fetchall_result(skip_columns, skip_rows)
        session.execute = AsyncMock(side_effect=[trend_result, skip_result])

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.daily_trend(days=2))

        assert len(result) == 2
        assert isinstance(result[0], DailyTrend)
        assert result[0].date == date(2026, 7, 1)
        assert result[0].plays == 30
        assert result[0].hours == 1.5
        assert result[0].skip_rate == 0.1
        assert result[1].skip_rate == 0.05
        assert session.execute.call_count == 2

    def test_mismatched_skip_dates_skip_rate_none(self) -> None:
        trend_columns = ["date", "plays", "hours"]
        trend_rows = [("2026-07-01", 10, 0.5)]
        skip_columns = ["date", "skip_rate"]
        skip_rows = [("2026-07-03", 0.2)]  # different date

        session = MagicMock(spec=AsyncSession)
        trend_result = _make_fetchall_result(trend_columns, trend_rows)
        skip_result = _make_fetchall_result(skip_columns, skip_rows)
        session.execute = AsyncMock(side_effect=[trend_result, skip_result])

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.daily_trend(days=3))

        assert result[0].skip_rate is None

    def test_date_as_datetime_object(self) -> None:
        trend_columns = ["date", "plays", "hours"]
        trend_rows = [(datetime(2026, 7, 1, 12, 30), 10, 0.5)]
        skip_columns = ["date", "skip_rate"]
        skip_rows = []

        session = MagicMock(spec=AsyncSession)
        trend_result = _make_fetchall_result(trend_columns, trend_rows)
        skip_result = _make_fetchall_result(skip_columns, skip_rows)
        session.execute = AsyncMock(side_effect=[trend_result, skip_result])

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.daily_trend(days=1))

        assert result[0].date == date(2026, 7, 1)

    def test_none_skip_rate_in_row_stays_none(self) -> None:
        trend_columns = ["date", "plays", "hours"]
        trend_rows = [("2026-07-01", 10, 0.5)]
        skip_columns = ["date", "skip_rate"]
        skip_rows = [("2026-07-01", None)]

        session = MagicMock(spec=AsyncSession)
        trend_result = _make_fetchall_result(trend_columns, trend_rows)
        skip_result = _make_fetchall_result(skip_columns, skip_rows)
        session.execute = AsyncMock(side_effect=[trend_result, skip_result])

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.daily_trend(days=1))

        assert result[0].skip_rate is None

    def test_empty_results(self) -> None:
        trend_columns = ["date", "plays", "hours"]
        skip_columns = ["date", "skip_rate"]

        session = MagicMock(spec=AsyncSession)
        trend_result = _make_fetchall_result(trend_columns, [])
        skip_result = _make_fetchall_result(skip_columns, [])
        session.execute = AsyncMock(side_effect=[trend_result, skip_result])

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.daily_trend())
        assert result == []

    def test_decimal_skip_rate(self) -> None:
        trend_columns = ["date", "plays", "hours"]
        trend_rows = [("2026-07-01", 10, 0.5)]
        skip_columns = ["date", "skip_rate"]
        skip_rows = [("2026-07-01", Decimal("0.1234"))]

        session = MagicMock(spec=AsyncSession)
        trend_result = _make_fetchall_result(trend_columns, trend_rows)
        skip_result = _make_fetchall_result(skip_columns, skip_rows)
        session.execute = AsyncMock(side_effect=[trend_result, skip_result])

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.daily_trend(days=1))

        assert result[0].skip_rate == 0.1234

    def test_cache_hit_skips_db(self) -> None:
        trend_columns = ["date", "plays", "hours"]
        skip_columns = ["date", "skip_rate"]

        session = MagicMock(spec=AsyncSession)
        trend_result = _make_fetchall_result(trend_columns, [])
        skip_result = _make_fetchall_result(skip_columns, [])
        session.execute = AsyncMock(side_effect=[trend_result, skip_result])

        svc = AnalyticsService(session)
        _asyncio_run(svc.daily_trend(days=30))
        assert session.execute.call_count == 2

        _asyncio_run(svc.daily_trend(days=30))
        assert session.execute.call_count == 2
        assert global_query_cache.hits == 1

    def test_data_anchor_included_in_cache_key(self) -> None:
        """When data_anchor_date is set, different anchors yield different cache keys."""
        trend_columns = ["date", "plays", "hours"]
        skip_columns = ["date", "skip_rate"]

        session1 = MagicMock(spec=AsyncSession)
        session1.execute = AsyncMock(
            side_effect=[
                _make_fetchall_result(trend_columns, [("2026-07-01", 10, 0.5)]),
                _make_fetchall_result(skip_columns, []),
            ]
        )
        session2 = MagicMock(spec=AsyncSession)
        session2.execute = AsyncMock(
            side_effect=[
                _make_fetchall_result(trend_columns, [("2026-07-01", 10, 0.5)]),
                _make_fetchall_result(skip_columns, []),
            ]
        )

        svc1 = AnalyticsService(session1, data_anchor_date=date(2026, 1, 1))
        svc2 = AnalyticsService(session2, data_anchor_date=date(2026, 6, 1))

        _asyncio_run(svc1.daily_trend(days=30))
        _asyncio_run(svc2.daily_trend(days=30))

        assert session1.execute.call_count == 2
        assert session2.execute.call_count == 2


# =============================================================================
# platform_breakdown
# =============================================================================


class TestPlatformBreakdown:
    def setup_method(self) -> None:
        _reset()

    def test_returns_platform_breakdown(self) -> None:
        columns = ["platform", "plays", "hours"]
        rows = [("spotify", 1000, 50.0), ("apple_music", 300, 15.0)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.platform_breakdown())

        assert len(result) == 2
        assert isinstance(result[0], PlatformUsageItem)
        assert result[0].platform == "spotify"
        assert result[1].platform == "apple_music"

    def test_none_hours_coerced(self) -> None:
        columns = ["platform", "plays", "hours"]
        rows = [("web", 50, None)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.platform_breakdown())
        assert result[0].hours == 0.0

    def test_cache_hit_skips_db(self) -> None:
        columns = ["platform", "plays", "hours"]
        rows = [("spotify", 10, 1.0)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        _asyncio_run(svc.platform_breakdown())
        assert session.execute.call_count == 1

        _asyncio_run(svc.platform_breakdown())
        assert session.execute.call_count == 1


# =============================================================================
# total_stats  (6 independent _fetch_one calls)
# =============================================================================


class TestTotalStats:
    def setup_method(self) -> None:
        _reset()

    def _build_total_results(
        self,
        plays: tuple[Any, ...] = (1000,),
        hours: tuple[Any, ...] = (50.5,),
        artists: tuple[Any, ...] = (200,),
        tracks: tuple[Any, ...] = (500,),
        span: tuple[Any, ...] = (2.5,),
        avg_daily: tuple[Any, ...] = (15.0,),
    ) -> list[MagicMock]:
        """Build 6 one_or_none-style result mocks for total_stats queries."""
        columns_map = [
            ["total_plays"],
            ["total_hours"],
            ["unique_artists"],
            ["unique_tracks"],
            ["timespan_years"],
            ["avg_daily_plays"],
        ]
        row_map = [plays, hours, artists, tracks, span, avg_daily]
        results: list[MagicMock] = []
        for cols, row in zip(columns_map, row_map):
            r = MagicMock()
            r.keys.return_value = cols
            r.one_or_none.return_value = row
            results.append(r)
        return results

    def test_returns_total_stats(self) -> None:
        session = MagicMock(spec=AsyncSession)
        results = self._build_total_results()
        session.execute = AsyncMock(side_effect=results)

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.total_stats())

        assert isinstance(result, TotalStats)
        assert result.total_plays == 1000
        assert result.total_hours == 50.5
        assert result.unique_artists == 200
        assert result.unique_tracks == 500
        assert result.timespan_years == 2.5
        assert result.avg_daily_plays == 15.0
        assert session.execute.call_count == 6

    def test_all_none_rows_returns_zeros(self) -> None:
        session = MagicMock(spec=AsyncSession)
        results = self._build_total_results(
            plays=(None,),  # one_or_none returns a tuple with None — still truthy!
        )
        # Actually one_or_none returning a tuple is truthy.  To simulate null
        # DB results we must return None from one_or_none().
        results = [
            _make_fetchone_result(["total_plays"], None),
            _make_fetchone_result(["total_hours"], None),
            _make_fetchone_result(["unique_artists"], None),
            _make_fetchone_result(["unique_tracks"], None),
            _make_fetchone_result(["timespan_years"], None),
            _make_fetchone_result(["avg_daily_plays"], None),
        ]
        session.execute = AsyncMock(side_effect=results)

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.total_stats())

        assert result.total_plays == 0
        assert result.total_hours == 0.0
        assert result.unique_artists == 0
        assert result.unique_tracks == 0
        assert result.timespan_years == 0.0
        assert result.avg_daily_plays == 0.0

    def test_partial_none_rows(self) -> None:
        """Some queries return data, others return None."""
        results = [
            _make_fetchone_result(["total_plays"], (500,)),
            _make_fetchone_result(["total_hours"], None),
            _make_fetchone_result(["unique_artists"], (50,)),
            _make_fetchone_result(["unique_tracks"], None),
            _make_fetchone_result(["timespan_years"], (1.0,)),
            _make_fetchone_result(["avg_daily_plays"], None),
        ]
        session = MagicMock(spec=AsyncSession)
        session.execute = AsyncMock(side_effect=results)

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.total_stats())

        assert result.total_plays == 500
        assert result.total_hours == 0.0
        assert result.unique_artists == 50
        assert result.unique_tracks == 0
        assert result.timespan_years == 1.0
        assert result.avg_daily_plays == 0.0

    def test_cache_hit_skips_db(self) -> None:
        session = MagicMock(spec=AsyncSession)
        results = self._build_total_results()
        session.execute = AsyncMock(side_effect=results)

        svc = AnalyticsService(session)
        _asyncio_run(svc.total_stats())
        assert session.execute.call_count == 6

        _asyncio_run(svc.total_stats())
        assert session.execute.call_count == 6  # cached
        assert global_query_cache.hits == 1


# =============================================================================
# streak
# =============================================================================


class TestStreak:
    def setup_method(self) -> None:
        _reset()

    def test_db_error_returns_zero_streak(self) -> None:
        """When execute raises an exception, streak catches it and returns zeros."""
        session = MagicMock(spec=AsyncSession)
        session.execute = AsyncMock(side_effect=RuntimeError("DB connection lost"))

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.streak(period_days=365))

        assert isinstance(result, ListeningStreak)
        assert result.current_streak_days == 0
        assert result.longest_streak_days == 0
        assert result.streak_start is None
        assert result.streak_end is None

    def test_null_row_returns_zero_streak(self) -> None:
        """When _fetch_one returns None, streak returns zeros."""
        columns = ["current_streak", "longest_streak", "streak_start", "streak_end"]
        session = MagicMock(spec=AsyncSession)
        result_mock = MagicMock()
        result_mock.keys.return_value = columns
        result_mock.one_or_none.return_value = None
        session.execute = AsyncMock(return_value=result_mock)

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.streak())

        assert result.current_streak_days == 0
        assert result.longest_streak_days == 0
        assert result.streak_start is None
        assert result.streak_end is None

    def test_streak_start_and_end_none_in_row(self) -> None:
        """Row returned but streak_start/streak_end are None."""
        columns = ["current_streak", "longest_streak", "streak_start", "streak_end"]
        session = MagicMock(spec=AsyncSession)
        result_mock = MagicMock()
        result_mock.keys.return_value = columns
        result_mock.one_or_none.return_value = (5, 10, None, None)
        session.execute = AsyncMock(return_value=result_mock)

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.streak())

        assert result.current_streak_days == 5
        assert result.longest_streak_days == 10
        assert result.streak_start is None
        assert result.streak_end is None

    def test_streak_not_cached(self) -> None:
        """streak() is NOT cached — repeated calls should hit DB each time."""
        columns = ["current_streak", "longest_streak", "streak_start", "streak_end"]
        session = MagicMock(spec=AsyncSession)
        result_mock = MagicMock()
        result_mock.keys.return_value = columns
        result_mock.one_or_none.return_value = (3, 7, None, None)
        session.execute = AsyncMock(return_value=result_mock)

        svc = AnalyticsService(session)
        _asyncio_run(svc.streak())
        assert session.execute.call_count == 1

        _asyncio_run(svc.streak())
        assert session.execute.call_count == 2  # not cached

    def test_data_anchor_passed_to_query(self) -> None:
        """When data_anchor_date is set, params include data_anchor."""
        columns = ["current_streak", "longest_streak", "streak_start", "streak_end"]
        session = MagicMock(spec=AsyncSession)
        result_mock = MagicMock()
        result_mock.keys.return_value = columns
        result_mock.one_or_none.return_value = (1, 1, None, None)
        session.execute = AsyncMock(return_value=result_mock)

        svc = AnalyticsService(session, data_anchor_date=date(2026, 3, 31))
        _asyncio_run(svc.streak(period_days=180))

        # Verify that data_anchor was passed in the params dict
        call_args = session.execute.call_args
        # params is the second positional arg
        params = call_args[0][1] if len(call_args[0]) > 1 else {}
        assert params.get("data_anchor") == date(2026, 3, 31)

    def test_zero_streak_values(self) -> None:
        """All streak values are 0 in the database row."""
        columns = ["current_streak", "longest_streak", "streak_start", "streak_end"]
        session = MagicMock(spec=AsyncSession)
        result_mock = MagicMock()
        result_mock.keys.return_value = columns
        result_mock.one_or_none.return_value = (0, 0, None, None)
        session.execute = AsyncMock(return_value=result_mock)

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.streak())

        assert result.current_streak_days == 0
        assert result.longest_streak_days == 0
        assert result.streak_start is None


# =============================================================================
# search_catalog (E-9: tracks, artists, albums and playlists in one field)
# =============================================================================

#: The columns the search statement selects, in order.
_SEARCH_COLUMNS = [
    "kind",
    "id",
    "name",
    "subtitle",
    "duration_ms",
    "display",
    "spotify_uri",
    "match_rank",
]


class TestSearchCatalog:
    def setup_method(self) -> None:
        _reset()

    def test_returns_every_kind_with_its_own_context(self) -> None:
        rows = [
            (
                "artist",
                1,
                "Queen",
                "",
                None,
                "Queen",
                "spotify:artist:1dfeR4HaWDbWqQkyWmB13v",
                0,
            ),
            (
                "track",
                2,
                "Bohemian Rhapsody",
                "Queen",
                354000,
                "Queen -- Bohemian Rhapsody",
                "spotify:track:7tFiyTwD0nx5a1eklYtX2J",
                0,
            ),
            (
                "album",
                3,
                "A Night at the Opera",
                "",
                None,
                "A Night at the Opera",
                "local:album:ebc92f294a1fa9c4",
                1,
            ),
        ]
        session = make_mock_session(_SEARCH_COLUMNS, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.search_catalog("queen"))

        assert [row.kind for row in result] == ["artist", "track", "album"]
        assert isinstance(result[0], SearchResult)
        assert result[1].id == 2
        assert result[1].name == "Bohemian Rhapsody"
        assert result[1].artist_name == "Queen"
        assert result[1].subtitle == "Queen"
        assert result[1].duration_ms == 354000
        assert result[1].display == "Queen -- Bohemian Rhapsody"
        assert result[1].spotify_id == "7tFiyTwD0nx5a1eklYtX2J"
        # A synthetic URI (KI-027) leaves the id empty so the surface falls back
        # to Spotify's search URL instead of linking a page that does not exist.
        assert result[0].artist_name == ""
        assert result[2].spotify_id is None

    def test_empty_query_returns_empty_list(self) -> None:
        session = make_mock_session(_SEARCH_COLUMNS)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.search_catalog(""))
        assert result == []
        session.execute.assert_not_called()

    def test_whitespace_query_returns_empty_list(self) -> None:
        session = make_mock_session(_SEARCH_COLUMNS)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.search_catalog("   \t  "))
        assert result == []
        session.execute.assert_not_called()

    def test_none_duration_ms_stays_none(self) -> None:
        rows = [("artist", 1, "Queen", "", None, "Queen", None, 0)]
        session = make_mock_session(_SEARCH_COLUMNS, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.search_catalog("queen"))

        assert result[0].duration_ms is None

    def test_no_results(self) -> None:
        session = make_mock_session(_SEARCH_COLUMNS, fetchall_rows=[])
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.search_catalog("zzz"))
        assert result == []

    def test_search_not_cached(self) -> None:
        """search_catalog() is NOT cached — repeated calls should hit DB."""
        rows = [("track", 1, "T", "A", 1000, "A -- T", None, 0)]
        session = make_mock_session(_SEARCH_COLUMNS, fetchall_rows=rows)
        svc = AnalyticsService(session)

        _asyncio_run(svc.search_catalog("T"))
        assert session.execute.call_count == 1

        _asyncio_run(svc.search_catalog("T"))
        assert session.execute.call_count == 2


# =============================================================================
# monthly_trend
# =============================================================================


class TestMonthlyTrend:
    def setup_method(self) -> None:
        _reset()

    def test_returns_monthly_trend(self) -> None:
        columns = ["year_month", "month_start", "plays", "hours"]
        rows = [
            ("2026-06", "2026-06-01", 500, 25.0),
            ("2026-07", "2026-07-01", 600, 30.5),
        ]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.monthly_trend())

        assert len(result) == 2
        assert isinstance(result[0], MonthlyTrend)
        assert result[0].year_month == "2026-06"
        assert result[0].plays == 500
        assert result[0].hours == 25.0
        assert result[1].year_month == "2026-07"

    def test_empty_returns_empty_list(self) -> None:
        session = make_mock_session(
            ["year_month", "month_start", "plays", "hours"], fetchall_rows=[]
        )
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.monthly_trend())
        assert result == []

    def test_decimal_hours(self) -> None:
        columns = ["year_month", "month_start", "plays", "hours"]
        rows = [("2026-01", "2026-01-01", 100, Decimal("12.5"))]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.monthly_trend())
        assert result[0].hours == 12.5

    def test_cache_hit_skips_db(self) -> None:
        columns = ["year_month", "month_start", "plays", "hours"]
        rows = [("2026-01", "2026-01-01", 100, 5.0)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        _asyncio_run(svc.monthly_trend())
        assert session.execute.call_count == 1

        _asyncio_run(svc.monthly_trend())
        assert session.execute.call_count == 1
        assert global_query_cache.hits == 1


# =============================================================================
# day_of_week_breakdown
# =============================================================================


class TestDayOfWeekBreakdown:
    def setup_method(self) -> None:
        _reset()

    def test_returns_day_of_week_breakdown(self) -> None:
        columns = ["day_num", "day_name", "plays", "hours", "skip_rate"]
        rows = [
            (0, "Sunday", 200, 10.0, 0.05),
            (1, "Monday", 150, 7.5, 0.03),
            (6, "Saturday", 300, 15.0, 0.08),
        ]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.day_of_week_breakdown())

        assert len(result) == 3
        assert isinstance(result[0], DayOfWeekBreakdown)
        assert result[0].day_num == 0
        assert result[0].day_name == "Sunday"
        assert result[0].skip_rate == 0.05

    def test_none_skip_rate_stays_none(self) -> None:
        columns = ["day_num", "day_name", "plays", "hours", "skip_rate"]
        rows = [(2, "Tuesday", 100, 5.0, None)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.day_of_week_breakdown())
        assert result[0].skip_rate is None

    def test_day_name_stripped(self) -> None:
        columns = ["day_num", "day_name", "plays", "hours", "skip_rate"]
        rows = [(3, "Wednesday  ", 50, 2.0, None)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.day_of_week_breakdown())
        assert result[0].day_name == "Wednesday"

    def test_missing_day_name_returns_empty_string(self) -> None:
        columns = ["day_num", "day_name", "plays", "hours", "skip_rate"]
        rows = [(4, None, 40, 1.5, None)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.day_of_week_breakdown())
        assert result[0].day_name == ""

    def test_cache_hit_skips_db(self) -> None:
        columns = ["day_num", "day_name", "plays", "hours", "skip_rate"]
        rows = [(0, "Sun", 10, 0.5, None)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        _asyncio_run(svc.day_of_week_breakdown())
        assert session.execute.call_count == 1

        _asyncio_run(svc.day_of_week_breakdown())
        assert session.execute.call_count == 1


# =============================================================================
# overall_skip_rate
# =============================================================================


class TestOverallSkipRate:
    def setup_method(self) -> None:
        _reset()

    def test_returns_skip_rate(self) -> None:
        columns = ["skip_rate"]
        row = (0.1234,)
        session = MagicMock(spec=AsyncSession)
        result_mock = MagicMock()
        result_mock.keys.return_value = columns
        result_mock.one_or_none.return_value = row
        session.execute = AsyncMock(return_value=result_mock)

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.overall_skip_rate())

        assert result == 0.1234

    def test_null_row_returns_none(self) -> None:
        columns = ["skip_rate"]
        session = MagicMock(spec=AsyncSession)
        result_mock = MagicMock()
        result_mock.keys.return_value = columns
        result_mock.one_or_none.return_value = None
        session.execute = AsyncMock(return_value=result_mock)

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.overall_skip_rate())

        assert result is None

    def test_not_cached(self) -> None:
        """overall_skip_rate() is NOT cached — repeated calls hit DB."""
        columns = ["skip_rate"]
        session = MagicMock(spec=AsyncSession)
        result_mock = MagicMock()
        result_mock.keys.return_value = columns
        result_mock.one_or_none.return_value = (0.25,)
        session.execute = AsyncMock(return_value=result_mock)

        svc = AnalyticsService(session)
        _asyncio_run(svc.overall_skip_rate())
        assert session.execute.call_count == 1

        _asyncio_run(svc.overall_skip_rate())
        assert session.execute.call_count == 2


# =============================================================================
# insights_summary  (composite — delegates to 7 sub-methods)
# =============================================================================


class TestInsightsSummary:
    def setup_method(self) -> None:
        _reset()

    def _build_insights_session(self) -> MagicMock:
        """Build a mock session for insights_summary with all 12 queries.

        Query order:
          1-6:  total_stats (6 x _fetch_one)
          7:    monthly_trend (_fetch_all)
          8:    day_of_week_breakdown (_fetch_all)
          9:    platform_breakdown (_fetch_all)
          10:   overall_skip_rate (_fetch_one)
          11:   top_artists all-time (_fetch_all)
          12:   top_tracks all-time (_fetch_all)
        """
        total_plays = _make_fetchone_result(["total_plays"], (1000,))
        total_hours = _make_fetchone_result(["total_hours"], (50.0,))
        unique_artists = _make_fetchone_result(["unique_artists"], (200,))
        unique_tracks = _make_fetchone_result(["unique_tracks"], (500,))
        span = _make_fetchone_result(["timespan_years"], (2.5,))
        avg_daily = _make_fetchone_result(["avg_daily_plays"], (15.0,))

        monthly = _make_fetchall_result(
            ["year_month", "month_start", "plays", "hours"],
            [("2026-07", "2026-07-01", 600, 30.0)],
        )
        dow = _make_fetchall_result(
            ["day_num", "day_name", "plays", "hours", "skip_rate"],
            [(0, "Sunday", 200, 10.0, 0.05)],
        )
        platform = _make_fetchall_result(
            ["platform", "plays", "hours"],
            [("spotify", 1000, 50.0)],
        )
        skip_rate = _make_fetchone_result(["skip_rate"], (0.1234,))
        artists = _make_fetchall_result(
            ["name", "plays", "hours", "genre_hint"],
            [("Artist A", 100, 5.0, "rock")],
        )
        tracks = _make_fetchall_result(
            ["name", "artist_name", "plays", "hours"],
            [("Track A", "Artist A", 80, 4.0)],
        )

        results = [
            total_plays,
            total_hours,
            unique_artists,
            unique_tracks,
            span,
            avg_daily,
            monthly,
            dow,
            platform,
            skip_rate,
            artists,
            tracks,
        ]
        session = MagicMock(spec=AsyncSession)
        session.execute = AsyncMock(side_effect=results)
        return session

    def test_returns_insights_summary(self) -> None:
        session = self._build_insights_session()
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.insights_summary())

        assert isinstance(result, InsightsSummary)
        assert result.total_stats.total_plays == 1000
        assert len(result.monthly_trend) == 1
        assert result.monthly_trend[0].year_month == "2026-07"
        assert len(result.day_of_week) == 1
        assert result.day_of_week[0].day_name == "Sunday"
        assert len(result.platform_breakdown) == 1
        assert result.platform_breakdown[0].platform == "spotify"
        assert result.overall_skip_rate == 0.1234
        assert len(result.top_artists_all_time) == 1
        assert len(result.top_tracks_all_time) == 1
        assert session.execute.call_count == 12

    def test_cache_hit_skips_all_sub_queries(self) -> None:
        session = self._build_insights_session()
        svc = AnalyticsService(session)

        _asyncio_run(svc.insights_summary())
        assert session.execute.call_count == 12

        # Second call — composite key already cached, no DB hits.
        _asyncio_run(svc.insights_summary())
        assert session.execute.call_count == 12  # no additional queries
        assert global_query_cache.hits == 1


# =============================================================================
# dashboard_summary  (composite — delegates to 6 sub-methods)
# =============================================================================


class TestDashboardSummary:
    def setup_method(self) -> None:
        _reset()

    def _build_dashboard_session(self) -> MagicMock:
        """Build a mock session for dashboard_summary with all 12 queries.

        Query order:
          1:    top_artists (_fetch_all)
          2:    top_tracks (_fetch_all)
          3-8:  total_stats (6 x _fetch_one)
          9:    hourly_patterns (_fetch_all)
          10:   platform_breakdown (_fetch_all)
          11-12: daily_trend (2 x _fetch_all)
        """
        artists = _make_fetchall_result(
            ["name", "plays", "hours", "genre_hint"],
            [("Artist D", 50, 2.5, "pop")],
        )
        tracks = _make_fetchall_result(
            ["name", "artist_name", "plays", "hours"],
            [("Track D", "Artist D", 40, 2.0)],
        )
        total_plays = _make_fetchone_result(["total_plays"], (500,))
        total_hours = _make_fetchone_result(["total_hours"], (25.0,))
        unique_artists = _make_fetchone_result(["unique_artists"], (100,))
        unique_tracks = _make_fetchone_result(["unique_tracks"], (250,))
        span = _make_fetchone_result(["timespan_years"], (1.5,))
        avg_daily = _make_fetchone_result(["avg_daily_plays"], (10.0,))
        hourly = _make_fetchall_result(
            ["hour", "plays", "avg_duration_seconds"],
            [(12, 100, 180.0)],
        )
        platform = _make_fetchall_result(
            ["platform", "plays", "hours"],
            [("spotify", 500, 25.0)],
        )
        trend = _make_fetchall_result(
            ["date", "plays", "hours"],
            [("2026-07-01", 30, 1.5)],
        )
        skip_rate = _make_fetchall_result(
            ["date", "skip_rate"],
            [("2026-07-01", 0.1)],
        )

        results = [
            artists,
            tracks,
            total_plays,
            total_hours,
            unique_artists,
            unique_tracks,
            span,
            avg_daily,
            hourly,
            platform,
            trend,
            skip_rate,
        ]
        session = MagicMock(spec=AsyncSession)
        session.execute = AsyncMock(side_effect=results)
        return session

    def test_returns_dashboard_summary(self) -> None:
        session = self._build_dashboard_session()
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.dashboard_summary())

        assert isinstance(result, DashboardSummary)
        assert len(result.top_artists) == 1
        assert result.top_artists[0].name == "Artist D"
        assert len(result.top_tracks) == 1
        assert result.total_stats.total_plays == 500
        assert len(result.hourly_patterns) == 1
        assert len(result.platform_breakdown) == 1
        assert len(result.recent_trend) == 1
        assert result.recent_trend[0].skip_rate == 0.1
        assert session.execute.call_count == 12

    def test_cache_hit_skips_all_sub_queries(self) -> None:
        session = self._build_dashboard_session()
        svc = AnalyticsService(session)

        _asyncio_run(svc.dashboard_summary())
        assert session.execute.call_count == 12

        _asyncio_run(svc.dashboard_summary())
        assert session.execute.call_count == 12
        assert global_query_cache.hits == 1

    def test_empty_dashboard(self) -> None:
        """All sub-methods return empty results."""
        session = MagicMock(spec=AsyncSession)

        empty_artists = _make_fetchall_result(
            ["name", "plays", "hours", "genre_hint"], []
        )
        empty_tracks = _make_fetchall_result(
            ["name", "artist_name", "plays", "hours"], []
        )
        # total_stats: 6 empty _fetch_one calls
        none_results = [
            _make_fetchone_result(["total_plays"], None),
            _make_fetchone_result(["total_hours"], None),
            _make_fetchone_result(["unique_artists"], None),
            _make_fetchone_result(["unique_tracks"], None),
            _make_fetchone_result(["timespan_years"], None),
            _make_fetchone_result(["avg_daily_plays"], None),
        ]
        empty_hourly = _make_fetchall_result(
            ["hour", "plays", "avg_duration_seconds"], []
        )
        empty_platform = _make_fetchall_result(["platform", "plays", "hours"], [])
        empty_trend = _make_fetchall_result(["date", "plays", "hours"], [])
        empty_skip = _make_fetchall_result(["date", "skip_rate"], [])

        results = [
            empty_artists,
            empty_tracks,
            *none_results,
            empty_hourly,
            empty_platform,
            empty_trend,
            empty_skip,
        ]
        session.execute = AsyncMock(side_effect=results)

        svc = AnalyticsService(session)
        result = _asyncio_run(svc.dashboard_summary())

        assert result.total_stats.total_plays == 0
        assert result.top_artists == []
        assert result.recent_trend == []


# =============================================================================
# Telemetry — verify DB query metrics are recorded
# =============================================================================


class TestTelemetryRecording:
    def setup_method(self) -> None:
        _reset()

    def test_db_telemetry_recorded_on_query(self) -> None:
        columns = ["name", "plays", "hours", "genre_hint"]
        rows = [("A", 10, 1.0, None)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        _asyncio_run(svc.top_artists())

        assert global_telemetry.db.total_queries >= 1
        assert global_telemetry.db.total_duration_ms >= 0.0

    def test_telemetry_slow_query_detected(self) -> None:
        """Queries over 200ms are counted as slow."""
        columns = ["name", "plays", "hours", "genre_hint"]
        rows = [("A", 10, 1.0, None)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        _asyncio_run(svc.top_artists())
        # With mocks, duration is near-instant so slow_queries should be 0
        # (unless the code deliberately slows things).
        assert global_telemetry.db.slow_queries_count == 0


# =============================================================================
# Cache isolation — data anchor in cache keys
# =============================================================================


class TestDataAnchorCacheKey:
    def setup_method(self) -> None:
        _reset()

    def test_data_anchor_defaults_to_none(self) -> None:
        """Without data_anchor_date, the cache key omits the anchor segment."""
        svc = AnalyticsService(MagicMock(spec=AsyncSession))
        key = svc._cache_key("test_method", param="value")
        assert "anchor=" not in key
        assert key == "test_method:param=value"

    def test_data_anchor_included_when_set(self) -> None:
        svc = AnalyticsService(
            MagicMock(spec=AsyncSession), data_anchor_date=date(2026, 7, 1)
        )
        key = svc._cache_key("test_method")
        assert "anchor=2026-07-01" in key

    def test_params_sorted_in_cache_key(self) -> None:
        svc = AnalyticsService(MagicMock(spec=AsyncSession))
        key = svc._cache_key("method", b=2, a=1)
        assert key == "method:a=1:b=2"


# =============================================================================
# export_history
# =============================================================================


class TestExportHistory:
    """The CSV export reads rows through ``export_history``.

    The route was written against this method before it existed, so ``/api/export``
    answered 503 ("service degraded") for every download.  These tests pin the
    row contract the route's ``csv.writer`` consumes.
    """

    def setup_method(self) -> None:
        _reset()

    def test_maps_rows_onto_history_export_rows(self) -> None:
        columns = ["track_name", "artist_name", "platform", "played_at"]
        played = datetime(2026, 9, 25, 14, 21, 42)
        rows = [("Bulletproof Heart", "My Chemical Romance", "spotify", played)]
        session = make_mock_session(columns, fetchall_rows=rows)
        svc = AnalyticsService(session)

        result = _asyncio_run(svc.export_history(period_days=365, limit=100))

        assert len(result) == 1
        assert isinstance(result[0], HistoryExportRow)
        assert result[0].track_name == "Bulletproof Heart"
        assert result[0].artist_name == "My Chemical Romance"
        assert result[0].platform == "spotify"
        assert result[0].played_at == played
        # The route calls ``.isoformat()`` on this, so it must be a datetime.
        assert result[0].played_at.isoformat().startswith("2026-09-25T14:21:42")

    def test_empty_history_is_an_empty_list(self) -> None:
        session = make_mock_session(
            ["track_name", "artist_name", "platform", "played_at"]
        )
        svc = AnalyticsService(session)

        assert _asyncio_run(svc.export_history()) == []

    def test_passes_the_window_and_limit_to_the_query(self) -> None:
        session = make_mock_session(
            ["track_name", "artist_name", "platform", "played_at"]
        )
        svc = AnalyticsService(session)

        _asyncio_run(svc.export_history(period_days=30, limit=7))

        stmt = session.execute.call_args.args[0]
        sql = str(stmt)
        assert "make_interval(days => :period_days)" in sql
        assert "LIMIT :limit" in sql
        # The query binds its own parameters, so the window travels inside the
        # statement rather than as a params dict on ``execute``.
        assert stmt._bindparams["period_days"].value == 30
        assert stmt._bindparams["limit"].value == 7
