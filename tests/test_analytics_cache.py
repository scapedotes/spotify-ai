"""Integration tests for cached AnalyticsService methods.

Verifies that ``top_artists()`` and ``hourly_patterns()`` use the
global query cache, returning cached results on repeated calls
and updating hit/miss counters correctly.
"""

import asyncio
from datetime import date
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from spotify_ai.analytics.cache import global_query_cache
from spotify_ai.analytics.schemas import (
    DayOfWeekBreakdown,
    HourlyPattern,
    ListeningStats,
    PlatformUsageItem,
    TopArtistResponse,
    TopTrackResponse,
)
from spotify_ai.analytics.service import AnalyticsService
from sqlalchemy.ext.asyncio import AsyncSession


def _make_mock_session(
    columns: list[str],
    rows: list[tuple[Any, ...]],
) -> MagicMock:
    """Create an AsyncSession mock whose ``execute`` returns *rows* with *columns*."""
    session = MagicMock(spec=AsyncSession)
    result_mock = MagicMock()
    result_mock.keys.return_value = columns
    result_mock.fetchall.return_value = rows
    session.execute = AsyncMock(return_value=result_mock)
    return session


def _reset_global_cache() -> None:
    global_query_cache.clear()
    global_query_cache.hits = 0
    global_query_cache.misses = 0


# =========================================================================
# top_artists caching
# =========================================================================


class TestTopArtistsCache:
    def setup_method(self) -> None:
        _reset_global_cache()

    def test_first_call_misses_second_hits(self) -> None:
        columns = ["name", "plays", "hours", "genre_hint"]
        rows = [
            ("Artist A", 100, 5.5, "rock"),
            ("Artist B", 50, 2.0, None),
        ]
        session = _make_mock_session(columns, rows)
        svc = AnalyticsService(session)

        result1 = asyncio.run(svc.top_artists(period_days=30, limit=10))
        assert len(result1) == 2
        assert isinstance(result1[0], TopArtistResponse)
        assert result1[0].name == "Artist A"
        assert session.execute.call_count == 1

        result2 = asyncio.run(svc.top_artists(period_days=30, limit=10))
        assert len(result2) == 2
        assert result2[0].name == "Artist A"
        assert session.execute.call_count == 1

    def test_different_params_different_cache_keys(self) -> None:
        columns = ["name", "plays", "hours", "genre_hint"]
        session = _make_mock_session(columns, [("X", 1, 0.1, None)])
        svc = AnalyticsService(session)

        asyncio.run(svc.top_artists(period_days=30, limit=10))
        assert session.execute.call_count == 1

        asyncio.run(svc.top_artists(period_days=7, limit=5))
        assert session.execute.call_count == 2

    def test_data_anchor_changes_cache_key(self) -> None:
        columns = ["name", "plays", "hours", "genre_hint"]
        rows = [("A", 10, 1.0, None)]
        session1 = _make_mock_session(columns, rows)
        session2 = _make_mock_session(columns, rows)

        svc1 = AnalyticsService(session1, data_anchor_date=date(2026, 3, 31))
        svc2 = AnalyticsService(session2, data_anchor_date=date(2026, 6, 30))

        asyncio.run(svc1.top_artists(period_days=30, limit=10))
        asyncio.run(svc2.top_artists(period_days=30, limit=10))

        assert session1.execute.call_count == 1
        assert session2.execute.call_count == 1


# =========================================================================
# hourly_patterns caching
# =========================================================================


class TestHourlyPatternsCache:
    def setup_method(self) -> None:
        _reset_global_cache()

    def test_first_call_misses_second_hits(self) -> None:
        columns = ["hour", "plays", "avg_duration_seconds"]
        rows = [
            (0, 100, 180.0),
            (12, 500, None),
        ]
        session = _make_mock_session(columns, rows)
        svc = AnalyticsService(session)

        result1 = asyncio.run(svc.hourly_patterns())
        assert len(result1) == 2
        assert isinstance(result1[0], HourlyPattern)
        assert result1[0].hour == 0
        assert result1[0].plays == 100
        assert session.execute.call_count == 1

        result2 = asyncio.run(svc.hourly_patterns())
        assert len(result2) == 2
        assert session.execute.call_count == 1

    def test_empty_result_still_cached(self) -> None:
        columns = ["hour", "plays", "avg_duration_seconds"]
        session = _make_mock_session(columns, [])
        svc = AnalyticsService(session)

        result1 = asyncio.run(svc.hourly_patterns())
        assert result1 == []
        assert session.execute.call_count == 1

        result2 = asyncio.run(svc.hourly_patterns())
        assert result2 == []
        assert session.execute.call_count == 1


# =========================================================================
# Cache stats accuracy
# =========================================================================


class TestCacheStats:
    def setup_method(self) -> None:
        _reset_global_cache()

    def test_cache_stats_reflect_calls(self) -> None:
        _reset_global_cache()
        columns = ["name", "plays", "hours", "genre_hint"]
        rows = [("A", 10, 1.0, None)]
        session = _make_mock_session(columns, rows)
        svc = AnalyticsService(session)

        asyncio.run(svc.top_artists(period_days=30, limit=10))
        assert global_query_cache.misses == 1
        assert global_query_cache.hits == 0

        asyncio.run(svc.top_artists(period_days=30, limit=10))
        assert global_query_cache.hits == 1

        stats = global_query_cache.get_stats()
        assert stats["active_entries"] >= 1
        assert stats["hits"] == 1
        assert stats["misses"] == 1
        assert stats["hit_ratio_percent"] == 50.0


class TestSystemStatusShowsCache:
    def setup_method(self) -> None:
        _reset_global_cache()

    def test_cached_methods_appear_in_global_stats(self) -> None:
        columns = ["name", "plays", "hours", "genre_hint"]
        rows = [("A", 10, 1.0, None)]

        session = _make_mock_session(columns, rows)
        svc = AnalyticsService(session)

        asyncio.run(svc.top_artists(period_days=30, limit=10))

        stats = global_query_cache.get_stats()
        assert stats["active_entries"] >= 1
        assert stats["misses"] >= 1


# =========================================================================
# top_tracks caching
# =========================================================================


class TestTopTracksCache:
    def setup_method(self) -> None:
        _reset_global_cache()

    def test_first_call_misses_second_hits(self) -> None:
        columns = ["name", "artist_name", "plays", "hours"]
        rows = [
            ("Track A", "Artist X", 200, 10.5),
            ("Track B", "Artist Y", 100, 5.0),
        ]
        session = _make_mock_session(columns, rows)
        svc = AnalyticsService(session)

        result1 = asyncio.run(svc.top_tracks(period_days=30, limit=10))
        assert len(result1) == 2
        assert isinstance(result1[0], TopTrackResponse)
        assert result1[0].name == "Track A"
        assert session.execute.call_count == 1

        result2 = asyncio.run(svc.top_tracks(period_days=30, limit=10))
        assert len(result2) == 2
        assert result2[0].name == "Track A"
        assert session.execute.call_count == 1

    def test_different_params_different_cache_keys(self) -> None:
        columns = ["name", "artist_name", "plays", "hours"]
        session = _make_mock_session(columns, [("X", "A", 1, 0.1)])
        svc = AnalyticsService(session)

        asyncio.run(svc.top_tracks(period_days=30, limit=10))
        assert session.execute.call_count == 1

        asyncio.run(svc.top_tracks(period_days=7, limit=5))
        assert session.execute.call_count == 2

    def test_empty_result_still_cached(self) -> None:
        columns = ["name", "artist_name", "plays", "hours"]
        session = _make_mock_session(columns, [])
        svc = AnalyticsService(session)

        result1 = asyncio.run(svc.top_tracks(period_days=30, limit=10))
        assert result1 == []
        assert session.execute.call_count == 1

        result2 = asyncio.run(svc.top_tracks(period_days=30, limit=10))
        assert result2 == []
        assert session.execute.call_count == 1


# =========================================================================
# platform_breakdown caching
# =========================================================================


class TestPlatformBreakdownCache:
    def setup_method(self) -> None:
        _reset_global_cache()

    def test_first_call_misses_second_hits(self) -> None:
        columns = ["platform", "plays", "hours"]
        rows = [("iOS", 500, 25.0), ("Android", 300, 15.0)]
        session = _make_mock_session(columns, rows)
        svc = AnalyticsService(session)

        result1 = asyncio.run(svc.platform_breakdown())
        assert len(result1) == 2
        assert isinstance(result1[0], PlatformUsageItem)
        assert result1[0].platform == "iOS"
        assert session.execute.call_count == 1

        result2 = asyncio.run(svc.platform_breakdown())
        assert len(result2) == 2
        assert session.execute.call_count == 1

    def test_empty_result_still_cached(self) -> None:
        columns = ["platform", "plays", "hours"]
        session = _make_mock_session(columns, [])
        svc = AnalyticsService(session)

        result1 = asyncio.run(svc.platform_breakdown())
        assert result1 == []
        assert session.execute.call_count == 1

        result2 = asyncio.run(svc.platform_breakdown())
        assert result2 == []
        assert session.execute.call_count == 1


# =========================================================================
# day_of_week_breakdown caching
# =========================================================================


class TestDayOfWeekBreakdownCache:
    def setup_method(self) -> None:
        _reset_global_cache()

    def test_first_call_misses_second_hits(self) -> None:
        columns = ["day_num", "day_name", "plays", "hours", "skip_rate"]
        rows = [(0, "Sunday", 200, 10.0, 0.05), (1, "Monday", 150, 7.5, None)]
        session = _make_mock_session(columns, rows)
        svc = AnalyticsService(session)

        result1 = asyncio.run(svc.day_of_week_breakdown())
        assert len(result1) == 2
        assert isinstance(result1[0], DayOfWeekBreakdown)
        assert result1[0].day_name == "Sunday"
        assert session.execute.call_count == 1

        result2 = asyncio.run(svc.day_of_week_breakdown())
        assert len(result2) == 2
        assert session.execute.call_count == 1


# =========================================================================
# genre_distribution caching
# =========================================================================


class TestGenreDistributionCache:
    def setup_method(self) -> None:
        _reset_global_cache()

    def test_first_call_misses_second_hits(self) -> None:
        columns = ["genre", "plays"]
        session = _make_mock_session(columns, [])
        svc = AnalyticsService(session)

        result1 = asyncio.run(svc.genre_distribution(period_days=30))
        assert isinstance(result1, list)
        assert session.execute.call_count == 1

        result2 = asyncio.run(svc.genre_distribution(period_days=30))
        assert isinstance(result2, list)
        assert session.execute.call_count == 1

    def test_different_params_different_cache_keys(self) -> None:
        columns = ["genre", "plays"]
        session = _make_mock_session(columns, [])
        svc = AnalyticsService(session)

        asyncio.run(svc.genre_distribution(period_days=30))
        assert session.execute.call_count == 1

        asyncio.run(svc.genre_distribution(period_days=90))
        assert session.execute.call_count == 2


# =========================================================================
# listening_stats caching
# =========================================================================


class TestListeningStatsCache:
    def setup_method(self) -> None:
        _reset_global_cache()

    def test_first_call_misses_second_hits(self) -> None:
        daily_columns = ["listen_date", "total_plays", "total_hours"]
        daily_rows = [("2026-01-01", 50, 2.5)]
        unique_columns = ["unique_artists", "unique_tracks"]
        unique_rows = [(10, 30)]

        # Session needs to handle two different queries:
        #  1) get_listening_stats_daily  → daily_columns / daily_rows
        #  2) get_unique_counts_range    → unique_columns / unique_rows
        session = MagicMock(spec=AsyncSession)

        daily_result = MagicMock()
        daily_result.keys.return_value = daily_columns
        daily_result.fetchall.return_value = daily_rows

        unique_result = MagicMock()
        unique_result.keys.return_value = unique_columns
        unique_result.one_or_none.return_value = unique_rows[0]

        session.execute = AsyncMock()
        session.execute.side_effect = [daily_result, unique_result]

        svc = AnalyticsService(session)

        result1 = asyncio.run(
            svc.listening_stats(from_date="2026-01-01", to_date="2026-01-01")
        )
        assert isinstance(result1, ListeningStats)
        assert result1.total_plays == 50
        assert session.execute.call_count == 2

        result2 = asyncio.run(
            svc.listening_stats(from_date="2026-01-01", to_date="2026-01-01")
        )
        assert isinstance(result2, ListeningStats)
        assert result2.total_plays == 50
        # Second call should be served from cache — no additional DB hits.
        assert session.execute.call_count == 2

    def test_different_dates_different_cache_keys(self) -> None:
        daily_columns = ["listen_date", "total_plays", "total_hours"]
        daily_rows = [("2026-01-01", 50, 2.5)]
        unique_columns = ["unique_artists", "unique_tracks"]
        unique_rows = [(10, 30)]

        def _make_mocked_session() -> MagicMock:
            """Create a fresh mock session for each call."""
            session = MagicMock(spec=AsyncSession)
            daily_result = MagicMock()
            daily_result.keys.return_value = daily_columns
            daily_result.fetchall.return_value = daily_rows
            unique_result = MagicMock()
            unique_result.keys.return_value = unique_columns
            unique_result.one_or_none.return_value = unique_rows[0]
            session.execute = AsyncMock(side_effect=[daily_result, unique_result])
            return session

        # First date range — should execute DB queries
        session1 = _make_mocked_session()
        svc1 = AnalyticsService(session1)
        asyncio.run(svc1.listening_stats(from_date="2026-01-01", to_date="2026-01-07"))
        assert session1.execute.call_count == 2

        # Different date range — should execute DB queries again (different cache key)
        session2 = _make_mocked_session()
        svc2 = AnalyticsService(session2)
        asyncio.run(svc2.listening_stats(from_date="2026-02-01", to_date="2026-02-07"))
        assert session2.execute.call_count == 2


# =========================================================================
# Telemetry flows through to the system status endpoint
# =========================================================================


class TestTelemetryFlowsToSystemStatus:
    def setup_method(self) -> None:
        _reset_global_cache()
        # Reset the global telemetry singleton so tests are isolated.
        from spotify_ai.analytics.telemetry import global_telemetry

        with global_telemetry._lock:
            global_telemetry.llm.total_calls = 0
            global_telemetry.llm.prompt_tokens = 0
            global_telemetry.llm.completion_tokens = 0
            global_telemetry.llm.estimated_cost_usd = 0.0
            global_telemetry.llm.total_latency_ms = 0.0
            global_telemetry.db.total_queries = 0
            global_telemetry.db.total_duration_ms = 0.0
            global_telemetry.db.slow_queries_count = 0
            global_telemetry.sse.active_connections = 0
            global_telemetry.sse.total_messages_sent = 0
            global_telemetry.sse.connection_errors = 0
            global_telemetry.recent_events.clear()

    def test_db_queries_record_telemetry_visible_in_summary(self) -> None:
        """Verify that calling a service method updates telemetry visible in get_summary()."""
        from spotify_ai.analytics.telemetry import global_telemetry

        columns = ["name", "plays", "hours", "genre_hint"]
        rows = [("A", 10, 1.0, None)]
        session = _make_mock_session(columns, rows)
        svc = AnalyticsService(session)

        asyncio.run(svc.top_artists(period_days=30, limit=10))

        summary = global_telemetry.get_summary()
        assert summary["database"]["total_queries"] >= 1
        assert summary["database"]["avg_duration_ms"] >= 0
        assert "recent_events" in summary
