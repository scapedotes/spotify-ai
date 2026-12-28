"""Property-based tests for SQL query invariants.

Uses Hypothesis to verify that every SQL query *builder* in
``spotify_ai.db.queries`` produces a valid ``TextClause`` with the structure
its callers depend on, whatever the input.  No database calls — these tests
validate SQL *generation* only.

I-3 added the ratchet at the bottom of this file: every public ``TextClause``
builder the module exports must be *called* here, so a new query cannot ship
without property tests, and a renamed one fails instead of drifting out.
"""

import inspect
import re
from datetime import date
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis.strategies import integers, lists, sampled_from, text
from spotify_ai.analytics.filters import TrackFilters, resolve_track_filters
from spotify_ai.db import queries
from spotify_ai.db.queries import (
    LIBRARY_FILTERS,
    LIBRARY_SORTS,
    MOOD_QUADRANTS,
    RADAR_AXES,
    RADAR_CURRENT,
    RADAR_PREVIOUS,
    SEARCH_KINDS,
    TEMPO_BUCKETS,
    TEMPO_EDGES,
    get_anniversary_plays,
    get_anniversary_windows,
    get_avg_daily_plays,
    get_daily_skip_rate,
    get_daily_trend,
    get_daily_trend_live,
    get_data_anchor,
    get_day_of_week_breakdown,
    get_genre_distribution,
    get_history_export,
    get_hourly_patterns,
    get_listening_stats_daily,
    get_listening_streak,
    get_monthly_trend,
    get_mood_map,
    get_mood_map_excluded,
    get_overall_skip_rate,
    get_platform_breakdown,
    get_rediscovery_queue,
    get_sound_radar,
    get_streak_calendar,
    get_tempo_breakdown,
    get_tempo_breakdown_excluded,
    get_timespan_years,
    get_top_artists,
    get_top_tracks,
    get_total_hours,
    get_total_plays,
    get_total_unique_artists,
    get_total_unique_tracks,
    get_tracks_needing_audio_features,
    get_tracks_needing_enrichment,
    get_tracks_needing_stats,
    get_tracks_needing_vibe_vectors,
    get_unique_counts_range,
    playlist_edit_rows,
    playlist_edit_source,
    playlist_export_rows,
    create_similar_candidates,
    create_similar_source_tracks,
    search_catalog,
    upsert_track_audio_features_stmt,
)
from sqlalchemy import TextClause

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

positive_ints = integers(min_value=1, max_value=36500)
small_ints = integers(min_value=1, max_value=500)
large_ints = integers(min_value=1000, max_value=100_000)
valid_text = text(
    min_size=0,
    max_size=200,
    alphabet="abcdefghijklmnopqrstuvwxyz ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-",
)
#: Text a user can actually paste into the one search field: any character,
#: including the LIKE wildcards ``%``/``_`` and the escape ``\``.  These mean
#: themselves; a property test proves the escaping survives the round trip.
wildcard_text = text(max_size=60)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _assert_textclause(result: object, expected_sql: str | None = None) -> None:
    """Assert *result* is a ``TextClause`` and optionally contains *expected_sql*."""
    assert isinstance(result, TextClause), (
        f"Expected TextClause, got {type(result).__name__}"
    )
    sql = str(result).upper()
    if expected_sql:
        assert expected_sql.upper() in sql, (
            f"Expected {expected_sql!r} in SQL: {sql[:200]}"
        )


# ---------------------------------------------------------------------------
# Top Artists
# ---------------------------------------------------------------------------


class TestTopArtists:
    """Property-based invariants for ``get_top_artists``."""

    @given(period_days=positive_ints, limit=small_ints)
    @settings(max_examples=50)
    def test_returns_textclause(self, period_days: int, limit: int) -> None:
        stmt = get_top_artists(period_days=period_days, limit=limit)
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt)
        assert "FROM listening_history" in sql or "FROM" in sql
        assert "ORDER BY" in sql
        assert "LIMIT" in sql

    @given(limit=integers(min_value=1, max_value=10))
    @settings(max_examples=10)
    def test_edge_limits(self, limit: int) -> None:
        stmt = get_top_artists(period_days=1, limit=limit)
        _assert_textclause(stmt, "LIMIT")
        assert ":limit" in str(stmt) or "LIMIT" in str(stmt)

    @given(period_days=large_ints)
    @settings(max_examples=5)
    def test_large_period(self, period_days: int) -> None:
        stmt = get_top_artists(period_days=period_days, limit=20)
        _assert_textclause(stmt, "INTERVAL")

    def test_selects_genre_hint_from_artist_genres(self) -> None:
        """``genre_hint`` must come from the query, not from the service default.

        The service maps ``r.get("genre_hint")`` onto the response, so a query
        that never selects the column leaves every leaderboard entry without a
        genre — invisible to tests that fabricate their own result rows.
        """
        sql = str(get_top_artists(period_days=365, limit=10))
        assert "genre_hint" in sql
        assert "jsonb_array_elements_text(a.genres)" in sql
        # An artist with no synced genres must yield NULL, not an empty string.
        assert "NULLIF" in sql


# ---------------------------------------------------------------------------
# History export
# ---------------------------------------------------------------------------


class TestHistoryExport:
    """``/api/export`` writes its CSV from these columns, by name.

    ``listening_history`` timestamps plays in ``ts``; the route calls
    ``record.played_at``, so the query has to alias the column.  Getting this
    wrong is not a visible SQL error — the export just 503s behind the degrade
    policy, which is how it shipped dead.
    """

    def test_selects_the_columns_the_csv_writes(self) -> None:
        sql = str(get_history_export(period_days=365, limit=100))
        for column in ("track_name", "artist_name", "platform", "played_at"):
            assert column in sql, column
        assert "lh.ts AS played_at" in sql

    def test_reads_the_plays_table_joined_to_tracks(self) -> None:
        sql = str(get_history_export(period_days=30, limit=10))
        assert "FROM listening_history lh" in sql
        assert "JOIN tracks t ON t.id = lh.track_id" in sql
        # An unknown artist must still export a row rather than dropping it.
        assert "LEFT JOIN artists a" in sql
        assert "COALESCE" in sql

    def test_windows_by_days_and_orders_newest_first(self) -> None:
        sql = str(get_history_export(period_days=90, limit=25))
        assert "make_interval(days => :period_days)" in sql
        assert "ORDER BY lh.ts DESC" in sql
        assert "LIMIT :limit" in sql

    @given(
        period_days=integers(min_value=1, max_value=3650),
        limit=integers(min_value=1, max_value=1000),
    )
    @settings(max_examples=10)
    def test_always_a_textclause_with_both_bounds(
        self, period_days: int, limit: int
    ) -> None:
        stmt = get_history_export(period_days=period_days, limit=limit)
        _assert_textclause(stmt, "LIMIT")
        assert stmt._bindparams["period_days"].value == period_days
        assert stmt._bindparams["limit"].value == limit


# ---------------------------------------------------------------------------
# Top Tracks
# ---------------------------------------------------------------------------


class TestTopTracks:
    """Property-based invariants for ``get_top_tracks``."""

    @given(period_days=positive_ints, limit=small_ints)
    @settings(max_examples=50)
    def test_returns_textclause(self, period_days: int, limit: int) -> None:
        stmt = get_top_tracks(period_days=period_days, limit=limit)
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt)
        assert "JOIN" in sql
        assert "ORDER BY" in sql
        assert "LIMIT" in sql

    @given(period_days=large_ints, limit=large_ints)
    @settings(max_examples=5)
    def test_large_values(self, period_days: int, limit: int) -> None:
        stmt = get_top_tracks(period_days=period_days, limit=limit)
        _assert_textclause(stmt, "LIMIT")


# ---------------------------------------------------------------------------
# Daily Trend
# ---------------------------------------------------------------------------


class TestDailyTrend:
    """Property-based invariants for ``get_daily_trend``."""

    @given(days=positive_ints)
    @settings(max_examples=50)
    def test_returns_textclause(self, days: int) -> None:
        stmt = get_daily_trend(days=days)
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt)
        assert "daily_listening" in sql
        assert "ORDER BY" in sql

    def test_min_days(self) -> None:
        stmt = get_daily_trend(days=1)
        _assert_textclause(stmt, "INTERVAL")

    def test_max_days(self) -> None:
        stmt = get_daily_trend(days=36500)
        _assert_textclause(stmt, "INTERVAL")


class TestDailyTrendLiveFallback:
    """Property-based invariants for the live ``get_daily_trend_live`` fallback."""

    @given(days=positive_ints)
    @settings(max_examples=50)
    def test_returns_textclause_against_listening_history(self, days: int) -> None:
        stmt = get_daily_trend_live(days=days)
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt)
        assert "listening_history" in sql
        assert "ORDER BY" in sql

    def test_min_and_max_days_bind_interval(self) -> None:
        _assert_textclause(get_daily_trend_live(days=1), "INTERVAL")
        _assert_textclause(get_daily_trend_live(days=36500), "INTERVAL")


# ---------------------------------------------------------------------------
# Daily Skip Rate
# ---------------------------------------------------------------------------


class TestDailySkipRate:
    """Property-based invariants for ``get_daily_skip_rate``."""

    @given(days=positive_ints)
    @settings(max_examples=50)
    def test_returns_textclause(self, days: int) -> None:
        stmt = get_daily_skip_rate(days=days)
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt)
        assert "skip_rate" in sql or "skipped" in sql
        assert "ORDER BY" in sql

    def test_single_day(self) -> None:
        stmt = get_daily_skip_rate(days=1)
        _assert_textclause(stmt, "CASE")


# ---------------------------------------------------------------------------
# Genre Distribution (placeholder)
# ---------------------------------------------------------------------------


class TestGenreDistribution:
    """Property-based invariants for ``get_genre_distribution``."""

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_expands_artist_genres(self, period_days: int) -> None:
        """The query reads genres from the artists genre column."""
        stmt = get_genre_distribution(period_days=period_days)
        _assert_textclause(stmt)
        for keyword in (
            "listening_history",
            "artists",
            "genres",
            "jsonb_array_elements_text",
        ):
            _assert_textclause(stmt, keyword)

    def test_binds_the_period_parameter(self) -> None:
        """The window is a bound parameter, not interpolated text."""
        stmt = get_genre_distribution(period_days=9999)
        _assert_textclause(stmt, "period_days")
        assert stmt.compile().params["period_days"] == 9999

    def test_orders_by_plays_and_limits(self) -> None:
        """Results are ranked by play count and capped for the chart."""
        stmt = get_genre_distribution(period_days=30)
        _assert_textclause(stmt, "ORDER BY plays DESC")
        _assert_textclause(stmt, "LIMIT 20")


# ---------------------------------------------------------------------------
# Tracks Needing Vibe Vectors
# ---------------------------------------------------------------------------


class TestTracksNeedingVibeVectors:
    """Property-based invariants for ``get_tracks_needing_vibe_vectors``."""

    @given(limit=small_ints)
    @settings(max_examples=20)
    def test_returns_textclause(self, limit: int) -> None:
        stmt = get_tracks_needing_vibe_vectors(limit=limit)
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt)
        assert "semantic_vibe_vectors" in sql
        assert "LIMIT" in sql


# ---------------------------------------------------------------------------
# Tracks Needing Stats
# ---------------------------------------------------------------------------


class TestTracksNeedingStats:
    """Property-based invariants for ``get_tracks_needing_stats``."""

    @given(limit=small_ints)
    @settings(max_examples=20)
    def test_returns_textclause(self, limit: int) -> None:
        stmt = get_tracks_needing_stats(limit=limit)
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt)
        assert "album_completion_rate" in sql or "historical_skip_ratio" in sql
        assert "LIMIT" in sql


# ---------------------------------------------------------------------------
# Tracks Needing Enrichment
# ---------------------------------------------------------------------------


class TestTracksNeedingEnrichment:
    """Property-based invariants for ``get_tracks_needing_enrichment``."""

    @given(limit=small_ints)
    @settings(max_examples=20)
    def test_default_mode(self, limit: int) -> None:
        stmt = get_tracks_needing_enrichment(limit=limit, mode="all")
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt)
        assert "LIMIT" in sql

    @given(limit=small_ints)
    @settings(max_examples=10)
    def test_lyrics_mode(self, limit: int) -> None:
        stmt = get_tracks_needing_enrichment(limit=limit, mode="lyrics")
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt)
        assert "lyrical_sentiment_score" in sql

    @given(limit=small_ints)
    @settings(max_examples=10)
    def test_cultural_mode(self, limit: int) -> None:
        stmt = get_tracks_needing_enrichment(limit=limit, mode="cultural")
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt)
        assert "cultural_relevance_tags" in sql


# ---------------------------------------------------------------------------
# Search (E-9: one field over tracks, artists, albums and playlists)
# ---------------------------------------------------------------------------


class TestSearchCatalog:
    """Property-based invariants for ``search_catalog``."""

    @given(query=valid_text, limit=small_ints)
    @settings(max_examples=50)
    def test_returns_textclause(self, query: str, limit: int) -> None:
        stmt = search_catalog(query=query, limit=limit)
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt).upper()
        assert "LOWER" in sql
        assert "LIMIT" in sql
        # Every kind is in the statement unless the caller narrows it, and the
        # user's own wildcards are escaped so no branch can match everything.
        assert sql.count("UNION ALL") == 3
        assert "ESCAPE" in sql

    @given(limit=large_ints)
    @settings(max_examples=5)
    def test_large_limit(self, limit: int) -> None:
        stmt = search_catalog(query="test", limit=limit)
        _assert_textclause(stmt, "LIMIT")

    def test_empty_query(self) -> None:
        """Empty search query still produces valid SQL with LOWER and LIMIT."""
        stmt = search_catalog(query="", limit=20)
        _assert_textclause(stmt, "LOWER")
        _assert_textclause(stmt, "LIMIT")


# ---------------------------------------------------------------------------
# Audio Feature Queries
# ---------------------------------------------------------------------------


class TestAudioFeatureQueriesProperty:
    """Property-based invariants for audio feature queries."""

    @given(limit=small_ints)
    @settings(max_examples=50)
    def test_get_tracks_needing_audio_features(self, limit: int) -> None:
        stmt = get_tracks_needing_audio_features(limit=limit)
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt).upper()
        assert "TRACK_FEATURES" in sql
        assert "LIMIT" in sql

    @given(track_id=positive_ints)
    @settings(max_examples=20)
    def test_upsert_track_audio_features_stmt(self, track_id: int) -> None:
        features = {
            "danceability": 0.5,
            "energy": 0.5,
            "loudness": -10.0,
            "speechiness": 0.05,
            "acousticness": 0.5,
            "instrumentalness": 0.0,
            "liveness": 0.1,
            "valence": 0.5,
            "tempo": 120.0,
            "key": 0,
            "mode": 1,
            "time_signature": 4,
        }
        vec = [0.5] * 12
        stmt = upsert_track_audio_features_stmt(track_id, features, vec)
        _assert_textclause(stmt, "INSERT INTO TRACK_FEATURES")
        sql = str(stmt).upper()
        assert "ON CONFLICT" in sql


# ---------------------------------------------------------------------------
# The arg-less aggregates: a fixed statement cannot be parameterised wrongly
# ---------------------------------------------------------------------------


def _assert_static(stmt: TextClause, *keywords: str) -> None:
    """A statement built from no caller input: bindless and keyword-complete.

    These builders take no arguments, so there is no input to shrink or fuzz.
    What is worth pinning is the half of the contract that *can* be wrong: the
    statement carries **no bind parameters at all**, so no caller can forget to
    bind one, and it still selects the column its page reads.
    ``TestEveryBuilderIsPropertyTested.test_every_builder_is_pure`` adds the
    purity half.
    """
    _assert_textclause(stmt, "SELECT")
    assert stmt._bindparams == {}, "a static query must carry no bind parameters"
    for keyword in keywords:
        _assert_textclause(stmt, keyword)


class TestStaticAggregates:
    """Total plays/hours/artists/tracks, timespan, monthly, weekday, skip, hour, platform."""

    def test_total_plays(self) -> None:
        _assert_static(get_total_plays(), "COUNT(*) AS total_plays")

    def test_total_hours(self) -> None:
        _assert_static(get_total_hours(), "SUM(ms_played)", "AS total_hours")

    def test_total_unique_artists(self) -> None:
        _assert_static(
            get_total_unique_artists(),
            "COUNT(DISTINCT t.artist_id)",
            "AS unique_artists",
        )

    def test_total_unique_tracks(self) -> None:
        _assert_static(
            get_total_unique_tracks(), "COUNT(DISTINCT track_id)", "AS unique_tracks"
        )

    def test_timespan_years(self) -> None:
        _assert_static(get_timespan_years(), "MAX(ts) - MIN(ts)", "AS timespan_years")

    def test_monthly_trend(self) -> None:
        _assert_static(
            get_monthly_trend(), "DATE_TRUNC('month'", "ORDER BY month_start"
        )

    def test_day_of_week_breakdown(self) -> None:
        _assert_static(
            get_day_of_week_breakdown(), "EXTRACT(DOW FROM lh.ts)", "ORDER BY day_num"
        )

    def test_overall_skip_rate(self) -> None:
        _assert_static(get_overall_skip_rate(), "lh.skipped = TRUE", "AS skip_rate")

    def test_avg_daily_plays(self) -> None:
        _assert_static(get_avg_daily_plays(), "AVG(cnt)", "AS avg_daily_plays")

    def test_hourly_patterns(self) -> None:
        _assert_static(get_hourly_patterns(), "FROM hourly_patterns", "ORDER BY hour")

    def test_platform_breakdown(self) -> None:
        _assert_static(
            get_platform_breakdown(), "FROM platform_usage", "ORDER BY plays DESC"
        )


# ---------------------------------------------------------------------------
# Range-scoped counters: the bounds are placeholders, never interpolated text
# ---------------------------------------------------------------------------


class TestListeningStatsDaily:
    """``get_listening_stats_daily`` — one row per date over a bound range."""

    def test_selects_the_three_columns_the_caller_reads(self) -> None:
        stmt = get_listening_stats_daily()
        _assert_textclause(stmt, "FROM daily_listening")
        _assert_textclause(stmt, "AS listen_date")
        _assert_textclause(stmt, "AS total_plays")
        _assert_textclause(stmt, "AS total_hours")
        _assert_textclause(stmt, "ORDER BY day")

    def test_both_range_bounds_are_placeholders_the_caller_must_bind(self) -> None:
        stmt = get_listening_stats_daily()
        assert set(stmt._bindparams) == {"from_date", "to_date"}


class TestUniqueCountsRange:
    """``get_unique_counts_range`` — the same range contract, two counts."""

    def test_counts_artists_reached_through_tracks(self) -> None:
        stmt = get_unique_counts_range()
        _assert_textclause(stmt, "COUNT(DISTINCT t.artist_id)")
        _assert_textclause(stmt, "COUNT(DISTINCT lh.track_id)")
        _assert_textclause(stmt, "JOIN tracks t ON t.id = lh.track_id")

    def test_both_range_bounds_are_placeholders_the_caller_must_bind(self) -> None:
        stmt = get_unique_counts_range()
        assert set(stmt._bindparams) == {"from_date", "to_date"}


# ---------------------------------------------------------------------------
# Mood map (C-3): the plotted points and the excluded remainder
# ---------------------------------------------------------------------------


class TestMoodMap:
    """``get_mood_map`` — one point per feature-bearing track in the window."""

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_the_window_is_a_bound_parameter(self, period_days: int) -> None:
        stmt = get_mood_map(period_days=period_days)
        _assert_textclause(stmt, "SELECT")
        assert stmt._bindparams["period_days"].value == period_days

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_every_point_lands_in_one_of_the_four_named_quadrants(
        self, period_days: int
    ) -> None:
        stmt = get_mood_map(period_days=period_days)
        for quadrant in MOOD_QUADRANTS:
            _assert_textclause(stmt, f"'{quadrant}'")
        _assert_textclause(stmt, "COUNT(*) OVER (PARTITION BY quadrant)")

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_missing_features_are_excluded_never_defaulted(
        self, period_days: int
    ) -> None:
        stmt = get_mood_map(period_days=period_days)
        _assert_textclause(stmt, "tf.energy IS NOT NULL")
        _assert_textclause(stmt, "tf.valence IS NOT NULL")
        # ``mapped_tracks`` is the SQL's own count over the rows it draws, so
        # the statement must plot *every* point in the window: a LIMIT would
        # make the denominator the map reports a lie.
        assert "LIMIT" not in str(stmt).upper()


class TestMoodMapExcluded:
    """``get_mood_map_excluded`` — the denominator and its excluded remainder."""

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_names_both_counts_over_the_same_window(self, period_days: int) -> None:
        stmt = get_mood_map_excluded(period_days=period_days)
        _assert_textclause(stmt, "AS played_tracks")
        _assert_textclause(stmt, "AS excluded_tracks")
        _assert_textclause(stmt, "COUNT(DISTINCT CASE")
        assert stmt._bindparams["period_days"].value == period_days

    def test_the_exclusion_is_the_predicate_the_map_itself_filters_on(self) -> None:
        """A track the map cannot place is one with no row, or a NULL pair."""
        stmt = get_mood_map_excluded(period_days=30)
        _assert_textclause(stmt, "LEFT JOIN track_features")
        _assert_textclause(stmt, "tf.track_id IS NULL")
        _assert_textclause(stmt, "tf.energy IS NULL")
        _assert_textclause(stmt, "tf.valence IS NULL")


# ---------------------------------------------------------------------------
# Tempo breakdown (C-8): the CASE tiles the number line, edges included
# ---------------------------------------------------------------------------


class TestTempoBreakdown:
    """``get_tempo_breakdown`` — play and track counts per BPM bucket."""

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_every_bucket_name_appears_in_the_case(self, period_days: int) -> None:
        stmt = get_tempo_breakdown(period_days=period_days)
        for bucket in TEMPO_BUCKETS:
            _assert_textclause(stmt, f"'{bucket}'")

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_the_case_carries_every_edge_and_leaves_no_gap(
        self, period_days: int
    ) -> None:
        stmt = get_tempo_breakdown(period_days=period_days)
        for index, (_name, _label, low, high) in enumerate(TEMPO_EDGES):
            # The trailing bucket is unbounded above and so is written as the
            # ELSE branch: it carries no ``>= low`` of its own on purpose.
            if low is not None and high is not None:
                _assert_textclause(stmt, f"tf.tempo >= {low}")
            if high is not None:
                _assert_textclause(stmt, f"tf.tempo < {high}")
            if index:
                assert TEMPO_EDGES[index - 1][3] == low, (
                    f"gap between {TEMPO_EDGES[index - 1][0]!r} and {_name!r}: "
                    "a tempo matching no branch would come back as NULL"
                )
        _assert_textclause(stmt, f"ELSE '{TEMPO_BUCKETS[-1]}'")

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_counts_only_positive_tempo_features(self, period_days: int) -> None:
        stmt = get_tempo_breakdown(period_days=period_days)
        _assert_textclause(stmt, "tf.tempo IS NOT NULL")
        _assert_textclause(stmt, "tf.tempo > 0")
        assert stmt._bindparams["period_days"].value == period_days


class TestSoundRadar:
    """``get_sound_radar`` — both series, one statement, one anchor."""

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_one_statement_carries_both_windows(self, period_days: int) -> None:
        """A row per window, keyed by ``series`` — not one query per series."""
        stmt = get_sound_radar(period_days=period_days)
        _assert_textclause(stmt, "AS series")
        for series in (RADAR_CURRENT, RADAR_PREVIOUS):
            _assert_textclause(stmt, f"'{series}'")
        _assert_textclause(stmt, "GROUP BY pp.series")
        assert stmt._bindparams["period_days"].value == period_days
        assert stmt._bindparams["data_anchor"].value is None

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_the_windows_tile_two_periods_back_from_one_anchor(
        self, period_days: int
    ) -> None:
        """The ghost ends exactly where the period begins: no gap, no overlap."""
        sql = " ".join(str(get_sound_radar(period_days=period_days)).split())
        current_start = "COALESCE(:data_anchor, (SELECT MAX(anchor_play.ts) FROM listening_history anchor_play)) - INTERVAL '1' DAY * :period_days"
        previous_start = f"{current_start[: -len(':period_days')]}(2 * :period_days)"
        assert current_start in sql
        assert previous_start in sql
        # the previous window is bounded above by the current window's start
        assert f"lh.ts >= {previous_start}" in sql

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_every_axis_is_averaged_over_its_own_usable_rows(
        self, period_days: int
    ) -> None:
        """Six means, each filtered by the same completeness predicate."""
        stmt = get_sound_radar(period_days=period_days)
        sql = str(stmt)
        assert sql.count("AVG(tf.") == len(RADAR_AXES)
        for axis in RADAR_AXES:
            _assert_textclause(stmt, f"AVG(tf.{axis}) FILTER (WHERE")
            _assert_textclause(stmt, f"tf.{axis} IS NOT NULL")
        # a mean is never defaulted: a missing window is a missing row
        assert "COALESCE(AVG" not in sql

    def test_the_denominator_travels_with_the_means(self) -> None:
        """Mapped and played counts ride on the row, so coverage is statable."""
        stmt = get_sound_radar(period_days=30)
        _assert_textclause(stmt, "AS played_tracks")
        _assert_textclause(stmt, "AS mapped_tracks")
        _assert_textclause(stmt, ":period_days AS period_days")


class TestTempoBreakdownExcluded:
    """``get_tempo_breakdown_excluded`` — the tempo denominator's remainder."""

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_names_both_counts_over_the_same_window(self, period_days: int) -> None:
        stmt = get_tempo_breakdown_excluded(period_days=period_days)
        _assert_textclause(stmt, "AS played_tracks")
        _assert_textclause(stmt, "AS excluded_tracks")
        assert stmt._bindparams["period_days"].value == period_days

    def test_excludes_exactly_the_three_cases_the_buckets_require(self) -> None:
        stmt = get_tempo_breakdown_excluded(period_days=30)
        _assert_textclause(stmt, "tf.track_id IS NULL")
        _assert_textclause(stmt, "tf.tempo IS NULL")
        _assert_textclause(stmt, "tf.tempo <= 0")


# ---------------------------------------------------------------------------
# Vibe vectors and the listening streak
# ---------------------------------------------------------------------------


class TestTracksNeedingVibeVectorsWindow:
    """``get_tracks_needing_vibe_vectors`` — both arguments are bound."""

    @given(limit=small_ints, min_plays=small_ints)
    @settings(max_examples=25)
    def test_limit_and_min_plays_are_bound_not_interpolated(
        self, limit: int, min_plays: int
    ) -> None:
        stmt = get_tracks_needing_vibe_vectors(limit=limit, min_plays=min_plays)
        _assert_textclause(stmt, "LIMIT :limit")
        _assert_textclause(stmt, "COALESCE(p.play_count, 0) >= :min_plays")
        assert stmt._bindparams["limit"].value == limit
        assert stmt._bindparams["min_plays"].value == min_plays

    @given(min_plays=small_ints)
    @settings(max_examples=15)
    def test_only_tracks_without_a_vector_are_returned(self, min_plays: int) -> None:
        stmt = get_tracks_needing_vibe_vectors(min_plays=min_plays)
        _assert_textclause(stmt, "WHERE svv.track_id IS NULL")


class TestListeningStreak:
    """``get_listening_streak`` — gaps-and-islands over a bound window."""

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_window_bound_columns_and_an_empty_window_of_zero(
        self, period_days: int
    ) -> None:
        stmt = get_listening_streak(period_days=period_days)
        _assert_textclause(stmt, "ROW_NUMBER() OVER (ORDER BY listen_date)")
        _assert_textclause(stmt, "AS current_streak")
        _assert_textclause(stmt, "AS longest_streak")
        # An empty window answers 0, never NULL — COALESCE wraps both lengths.
        _assert_textclause(stmt, "COALESCE")
        assert stmt._bindparams["period_days"].value == period_days


class TestStreakCalendar:
    """``get_streak_calendar`` (C-14) — a year of days off the ``daily_listening`` matview."""

    @given(days=positive_ints)
    @settings(max_examples=20)
    def test_the_window_is_bound_and_the_source_is_the_matview(self, days: int) -> None:
        stmt = get_streak_calendar(days=days)
        _assert_textclause(stmt, "FROM daily_listening")
        _assert_textclause(stmt, "AS listen_date")
        _assert_textclause(stmt, "AS total_plays")
        _assert_textclause(stmt, "CAST(:data_anchor AS DATE)")
        assert stmt._bindparams["days"].value == days

    def test_the_window_never_falls_back_to_the_wall_clock(self) -> None:
        """KI-006: the dataset stops in the past, so ``CURRENT_DATE`` would be empty."""
        sql = str(get_streak_calendar(days=365))
        assert "CURRENT_DATE" not in sql
        assert "NOW()" not in sql
        assert re.search(r"FROM\s+daily_listening", sql)


# ---------------------------------------------------------------------------
# Search (E-9): the bound term is escaped, the ranking is kind-independent
# ---------------------------------------------------------------------------


def _unescape_like(escaped: str) -> str:
    """The inverse of ``_like_term``: drop one level of LIKE escaping."""
    out: list[str] = []
    index = 0
    while index < len(escaped):
        if escaped[index] == "\\":
            index += 1  # the next character is literal, backslash included
        out.append(escaped[index])
        index += 1
    return "".join(out)


def _unescaped_wildcards(pattern: str) -> int:
    """How many ``%``/``_`` in *pattern* are **not** escaped by a backslash.

    This is the count Postgres itself would act on with the default
    ``ESCAPE '\\'``: ``\\`` is a literal backslash, ``\\%`` a literal percent,
    and only a wildcard outside such a pair is a wildcard.  The bound
    ``pattern``/``prefix`` spend exactly two and one such wildcard of their own
    respectively; anything the term contributes is a widening bug.
    """
    count = 0
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            index += 2  # the next character is literal, wildcard or not
            continue
        if char in ("%", "_"):
            count += 1
        index += 1
    return count


def _bound_str(stmt: TextClause, name: str) -> str:
    """The string value *stmt* binds to *name*, asserted to be a string."""
    value = stmt._bindparams[name].value
    assert isinstance(value, str), f"{name} is bound to {value!r}"
    return value


class TestLikeTermEscaping:
    """``_like_term`` — the user's wildcards mean themselves, losslessly."""

    @given(term=wildcard_text)
    @settings(max_examples=200)
    def test_no_wildcard_survives_unescaped(self, term: str) -> None:
        assert _unescaped_wildcards(queries._like_term(term)) == 0

    @given(term=wildcard_text)
    @settings(max_examples=100)
    def test_escaping_round_trips_the_typed_term(self, term: str) -> None:
        assert _unescape_like(queries._like_term(term)) == term

    @given(term=wildcard_text)
    @settings(max_examples=100)
    def test_the_wildcard_character_itself_searches_literally(self, term: str) -> None:
        """A lone ``%`` must not become "match the whole catalogue"."""
        escaped = queries._like_term("%")
        assert escaped == "\\%"
        assert len(queries._like_term(term + "%")) == len(escaped) + len(
            queries._like_term(term)
        )


class TestSearchCatalogBindings:
    """``search_catalog`` — what the statement binds, and in which order."""

    @given(query=wildcard_text, limit=small_ints)
    @settings(max_examples=50)
    def test_the_bound_patterns_carry_the_escaped_term(
        self, query: str, limit: int
    ) -> None:
        stmt = search_catalog(query=query, limit=limit)
        term = query.strip()
        escaped = queries._like_term(term)
        assert stmt._bindparams["pattern"].value == f"%{escaped}%"
        assert stmt._bindparams["prefix"].value == f"{escaped}%"
        assert stmt._bindparams["exact"].value == term
        assert stmt._bindparams["limit"].value == limit

    @given(query=wildcard_text)
    @settings(max_examples=25)
    def test_the_term_contributes_no_wildcard_of_its_own(self, query: str) -> None:
        """Nothing the user typed may widen a LIKE — only the wrappers may."""
        term = query.strip()
        stmt = search_catalog(query=term)
        pattern = stmt._bindparams["pattern"].value
        prefix = stmt._bindparams["prefix"].value
        assert isinstance(pattern, str) and isinstance(prefix, str)
        # ``%term%`` and ``term%`` each own exactly one unescaped wildcard.
        assert _unescaped_wildcards(pattern) == 2
        assert _unescaped_wildcards(prefix) == 1

    def test_the_branch_order_follows_SEARCH_KINDS_not_the_caller(self) -> None:
        """A caller's argument order must not change the SQL it gets back."""
        forward = str(search_catalog("x", kinds=SEARCH_KINDS))
        backwards = str(search_catalog("x", kinds=tuple(reversed(SEARCH_KINDS))))
        assert forward == backwards
        assert forward.count("UNION ALL") == len(SEARCH_KINDS) - 1

    def test_unknown_kinds_are_dropped_and_a_lone_kind_unions_nothing(self) -> None:
        assert (
            str(search_catalog("x", kinds=("track", "nonsense"))).count("UNION ALL")
            == 0
        )

    def test_no_kind_at_all_is_a_programming_error(self) -> None:
        with pytest.raises(ValueError):
            search_catalog("x", kinds=())


# ---------------------------------------------------------------------------
# The tempo edges: a malformed table must fail loudly, never silently (I-3)
# ---------------------------------------------------------------------------


class TestTempoEdgesAreValidated:
    """``_tempo_case_expression`` refuses a table that would leave a gap.

    That guard is the whole reason *"the buckets sum to the feature-bearing
    tracks"* holds: a tempo matching no branch comes back as a ``NULL`` bucket —
    invisible to the caller, still counted in the window total.  It runs **once
    per process**, at import, because the statement's ``CASE`` is baked into
    :data:`_TEMPO_CASE`; so the only honest way to exercise it is to call the
    builder itself with a malformed table, which is what these properties do.
    """

    def test_the_shipped_table_tiles_the_number_line(self) -> None:
        """The positive half: the table in the code today satisfies its guard."""
        sql = str(get_tempo_breakdown(period_days=30))
        for bucket in TEMPO_BUCKETS:
            assert f"'{bucket}'" in sql

    @pytest.mark.parametrize(
        "edges",
        [
            (),  # nothing at all
            (("Slow", "Slow", 90, 120),),  # first bucket bounded below
            (("All", "All", None, None),),  # unbounded on both sides
            (  # a bucket unbounded above, with another after it
                ("Slow", "Slow", None, 90),
                ("Mid", "Mid", 90, None),
                ("Fast", "Fast", 150, None),
            ),
            (  # a gap: 90 to 120 matches no branch at all
                ("Slow", "Slow", None, 90),
                ("Fast", "Fast", 120, None),
            ),
        ],
    )
    def test_the_builder_refuses_it(self, monkeypatch, edges: tuple) -> None:
        monkeypatch.setattr(queries, "TEMPO_EDGES", edges)
        with pytest.raises(ValueError):
            queries._tempo_case_expression()

    def test_a_table_that_tiles_is_accepted(self, monkeypatch) -> None:
        table = (
            ("Slow", "Slow", None, 90),
            ("Medium", "Medium", 90, 120),
            ("Fast", "Fast", 120, None),
        )
        monkeypatch.setattr(queries, "TEMPO_EDGES", table)
        case = queries._tempo_case_expression()
        assert "tf.tempo >= 90" in case
        assert "ELSE 'Fast'" in case


# ---------------------------------------------------------------------------
# The library grid and its counts (D-1)
# ---------------------------------------------------------------------------


class TestLibraryGrid:
    """``library_grid`` — one scan, and never a bound ``None`` for asyncpg.

    The statement builds its predicates instead of binding nullable parameters,
    because a bound ``None`` reaches asyncpg without a type.  That is a property
    of the *generated SQL* and can be checked here without a database: with no
    search and no filter the statement must carry no bind parameters at all.
    """

    def test_returns_textclause_with_the_three_counts(self) -> None:
        stmt = queries.library_grid()
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt).upper()
        assert "MATCHED_TOTAL" in sql
        assert "MATCHED_OWNED" in sql
        assert "MATCHED_FOLLOWED" in sql
        # The classification is the shared CTE text, so the grid and the counts
        # query cannot disagree about what "owned" means.
        assert queries._OWNERSHIP_CTES in str(stmt)

    def test_no_search_and_no_filter_bind_nothing(self) -> None:
        assert set(queries.library_grid()._bindparams) == set()
        assert set(queries.library_grid(query="   ")._bindparams) == set()

    def test_a_filter_binds_only_the_ownership(self) -> None:
        stmt = queries.library_grid(ownership="owned")
        assert set(stmt._bindparams) == {"ownership"}
        assert stmt._bindparams["ownership"].value == "owned"

    def test_a_term_binds_one_escaped_pattern(self) -> None:
        stmt = queries.library_grid(query="50% off")
        assert set(stmt._bindparams) == {"pattern"}
        assert stmt._bindparams["pattern"].value == f"%{queries._like_term('50% off')}%"

    def test_an_unknown_sort_or_filter_is_refused(self) -> None:
        with pytest.raises(ValueError):
            queries.library_grid(sort="bogus")
        with pytest.raises(ValueError):
            queries.library_grid(ownership="bogus")

    @given(sort=sampled_from(LIBRARY_SORTS), ownership=sampled_from(LIBRARY_FILTERS))
    @settings(max_examples=20)
    def test_every_sort_and_filter_pair_is_pure(
        self, sort: str, ownership: str
    ) -> None:
        first = str(queries.library_grid(sort=sort, ownership=ownership))
        assert str(queries.library_grid(sort=sort, ownership=ownership)) == first

    def test_every_sort_orders_by_its_own_clause(self) -> None:
        for sort in LIBRARY_SORTS:
            assert queries._LIBRARY_ORDERS[sort] in str(queries.library_grid(sort=sort))

    @given(term=wildcard_text)
    @settings(max_examples=50)
    def test_a_search_term_cannot_widen_the_match(self, term: str) -> None:
        stmt = queries.library_grid(query=term)
        if "pattern" not in stmt._bindparams:
            assert not term.strip(), "a term that is not blank must bind a pattern"
            return
        # the grid's own two wildcards, and nothing the term contributed
        assert _unescaped_wildcards(_bound_str(stmt, "pattern")) == 2


class TestLibraryCounts:
    """``library_counts`` — the grid's classification, counts only."""

    def test_returns_textclause_with_the_three_counts(self) -> None:
        stmt = queries.library_counts()
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt).upper()
        assert " AS TOTAL" in sql
        assert " AS OWNED" in sql
        assert " AS FOLLOWED" in sql
        assert queries._OWNERSHIP_CTES in str(stmt)

    def test_no_term_binds_nothing(self) -> None:
        assert set(queries.library_counts()._bindparams) == set()
        assert set(queries.library_counts(query="   ")._bindparams) == set()

    def test_a_term_binds_one_escaped_pattern(self) -> None:
        stmt = queries.library_counts(query="50%")
        assert set(stmt._bindparams) == {"pattern"}
        assert stmt._bindparams["pattern"].value == f"%{queries._like_term('50%')}%"

    @given(term=wildcard_text)
    @settings(max_examples=50)
    def test_a_search_term_cannot_widen_the_match(self, term: str) -> None:
        stmt = queries.library_counts(query=term)
        if "pattern" not in stmt._bindparams:
            assert not term.strip(), "a term that is not blank must bind a pattern"
            return
        assert _unescaped_wildcards(_bound_str(stmt, "pattern")) == 2

    def test_it_is_pure(self) -> None:
        first = str(queries.library_counts(query="emo"))
        assert str(queries.library_counts(query="emo")) == first


# ---------------------------------------------------------------------------
# The playlist detail builders (D-2)
# ---------------------------------------------------------------------------


class TestPlaylistHeader:
    """``playlist_header`` — the grid's classification, and real durations."""

    def test_returns_textclause_with_the_shared_classification(self) -> None:
        stmt = queries.playlist_header(7)
        _assert_textclause(stmt, "SELECT")
        # The same CTE text D-1's grid uses: the header and the grid cannot
        # call one playlist two different things.
        assert queries._OWNERSHIP_CTES in str(stmt)
        sql = str(stmt).upper()
        assert " AS OWNERSHIP" in sql
        assert " AS TRACK_COUNT" in sql

    def test_the_total_is_summed_from_the_tracks_not_the_stored_column(self) -> None:
        sql = str(queries.playlist_header(7))
        assert "COALESCE(sum(t.duration_ms), 0)" in sql
        assert "p.total_duration_ms" not in sql

    def test_the_header_carries_the_first_and_last_addition(self) -> None:
        sql = str(queries.playlist_header(7))
        assert "AS first_added_at" in sql
        assert "AS last_added_at" in sql

    def test_the_playlist_id_is_the_single_bound_parameter(self) -> None:
        stmt = queries.playlist_header(7)
        assert set(stmt._bindparams) == {"playlist_id"}
        assert stmt._bindparams["playlist_id"].value == 7

    @given(playlist_id=integers(min_value=1, max_value=2**31 - 1))
    @settings(max_examples=50)
    def test_every_playlist_id_is_pure(self, playlist_id: int) -> None:
        first = str(queries.playlist_header(playlist_id))
        assert str(queries.playlist_header(playlist_id)) == first


class TestPlaylistTracksPage:
    """``playlist_tracks_page`` — the playlist's own order, paged by keyset."""

    def test_returns_textclause_in_playlist_order(self) -> None:
        stmt = queries.playlist_tracks_page(7)
        _assert_textclause(stmt, "SELECT")
        assert "ORDER BY pt.position, pt.id" in str(stmt)

    def test_the_keyset_is_a_cast_pair_and_never_an_offset(self) -> None:
        sql = re.sub(r"\s+", " ", str(queries.playlist_tracks_page(7)))
        assert "OFFSET" not in sql.upper()
        assert "CAST(:after_position AS integer) IS NULL" in sql
        assert (
            "(pt.position, pt.id) > ( CAST(:after_position AS integer),"
            " CAST(:after_id AS bigint) )" in sql
        )

    def test_the_first_page_binds_typed_nulls(self) -> None:
        stmt = queries.playlist_tracks_page(7, limit=25)
        assert set(stmt._bindparams) == {
            "playlist_id",
            "limit",
            "after_position",
            "after_id",
        }
        assert stmt._bindparams["after_position"].value is None
        assert stmt._bindparams["after_id"].value is None
        assert stmt._bindparams["limit"].value == 25

    @given(
        playlist_id=integers(min_value=1, max_value=2**31 - 1),
        limit=integers(min_value=1, max_value=200),
        position=integers(min_value=0, max_value=10**6),
        row_id=integers(min_value=0, max_value=10**12),
    )
    @settings(max_examples=50)
    def test_every_cursor_page_is_pure(
        self, playlist_id: int, limit: int, position: int, row_id: int
    ) -> None:
        first = str(
            queries.playlist_tracks_page(
                playlist_id, limit=limit, after_position=position, after_id=row_id
            )
        )
        assert (
            str(
                queries.playlist_tracks_page(
                    playlist_id, limit=limit, after_position=position, after_id=row_id
                )
            )
            == first
        )


class TestPlaylistFeatureAverages:
    """``playlist_feature_averages`` — means over the measured tracks only."""

    def test_returns_textclause_over_the_feature_rows(self) -> None:
        stmt = queries.playlist_feature_averages(7)
        _assert_textclause(stmt, "SELECT")
        sql = re.sub(r"\s+", " ", str(stmt))
        assert "JOIN track_features tf ON tf.track_id = pt.track_id" in sql
        assert "count(*) AS tracks_with_features" in sql
        for feature in ("danceability", "energy", "valence", "tempo", "loudness"):
            assert f"avg(tf.{feature})" in sql, feature

    def test_the_playlist_id_is_the_single_bound_parameter(self) -> None:
        stmt = queries.playlist_feature_averages(7)
        assert set(stmt._bindparams) == {"playlist_id"}
        assert stmt._bindparams["playlist_id"].value == 7

    @given(playlist_id=integers(min_value=1, max_value=2**31 - 1))
    @settings(max_examples=50)
    def test_every_playlist_id_is_pure(self, playlist_id: int) -> None:
        first = str(queries.playlist_feature_averages(playlist_id))
        assert str(queries.playlist_feature_averages(playlist_id)) == first


# ---------------------------------------------------------------------------
# Playlist insights (D-6)
# ---------------------------------------------------------------------------


class TestPlaylistInsightBuilders:
    """The six D-6 builders: playlist_tracks ⋈ listening_history on track_id."""

    #: Every builder this class property-tests.
    BUILDERS = (
        "playlist_play_coverage",
        "playlist_track_plays",
        "playlist_never_played",
        "playlist_tempo_distribution",
        "playlist_mood_distribution",
        "playlist_artist_concentration",
    )

    def test_every_builder_returns_a_textclause(self) -> None:
        """The ratchet reads this module's source, so each builder is *called*.

        A name reached only through ``getattr`` would not count as exercised:
        the ratchet scans the file for ``<builder>(`` to prove a new query
        cannot ship behind an indirection.
        """
        for stmt in (
            queries.playlist_play_coverage(7),
            queries.playlist_track_plays(7),
            queries.playlist_never_played(7),
            queries.playlist_tempo_distribution(7),
            queries.playlist_mood_distribution(7),
            queries.playlist_artist_concentration(7),
        ):
            _assert_textclause(stmt, "SELECT")

    def test_the_playlist_id_is_always_a_bound_parameter(self) -> None:
        for name in self.BUILDERS:
            stmt = getattr(queries, name)(7)
            assert ":playlist_id" in str(stmt), name
            assert stmt._bindparams["playlist_id"].value == 7, name

    def test_the_history_is_joined_on_track_id_through_the_member_set(self) -> None:
        """One member set, one played set — reused, not rewritten per builder."""
        member = re.sub(r"\s+", " ", queries._PLAYLIST_MEMBER_CTE)
        plays = re.sub(r"\s+", " ", queries._PLAYLIST_PLAYS_CTE)
        for name in self.BUILDERS:
            sql = re.sub(r"\s+", " ", str(getattr(queries, name)(7)))
            assert member in sql, name
        for name in ("playlist_play_coverage", "playlist_track_plays"):
            sql = re.sub(r"\s+", " ", str(getattr(queries, name)(7)))
            assert plays in sql, name

    def test_the_neglected_list_is_the_complement_of_the_played_set(self) -> None:
        sql = re.sub(r"\s+", " ", str(queries.playlist_never_played(7)))
        assert "LEFT JOIN playlist_plays p ON p.track_id = m.track_id" in sql
        assert "WHERE p.track_id IS NULL" in sql

    def test_the_limit_builders_bind_the_limit(self) -> None:
        for name in (
            "playlist_track_plays",
            "playlist_never_played",
            "playlist_artist_concentration",
        ):
            stmt = getattr(queries, name)(7, limit=25)
            assert stmt._bindparams["limit"].value == 25, name
            assert "LIMIT :limit" in str(stmt), name

    @given(playlist_id=integers(min_value=1, max_value=2**31 - 1))
    @settings(max_examples=50)
    def test_every_builder_is_pure_for_any_playlist_id(self, playlist_id: int) -> None:
        for name in self.BUILDERS:
            builder = getattr(queries, name)
            first = str(builder(playlist_id))
            assert str(builder(playlist_id)) == first, name


# ---------------------------------------------------------------------------
# The playback history and the track-context builders (C-5)
# The D-4 track filters — one predicate fragment and the two readers that use it
# ---------------------------------------------------------------------------


def _filters(**params: str):
    """A resolved D-4 filter set from a query-string mapping."""
    return resolve_track_filters(params).applied


class TestTrackFilterSQL:
    """``track_filter_sql`` — one fragment, and a refusal instead of a silent drop."""

    def test_every_filter_becomes_a_predicate_on_a_real_column(self) -> None:
        filters = _filters(
            bpm_min="100",
            bpm_max="140",
            genre="hip hop",
            mood="Angry",
            popularity_min="40",
        )
        fragment = queries.track_filter_sql(filters)
        assert fragment.active
        assert "tf.tempo >= :bpm_min" in fragment.where
        assert "tf.tempo <= :bpm_max" in fragment.where
        assert "lower(genre_tag.tag) = lower(:genre)" in fragment.where
        assert "= :mood" in fragment.where
        assert "a.popularity >= :popularity_min" in fragment.where
        assert set(fragment.params) == {
            "bpm_min",
            "bpm_max",
            "genre",
            "mood",
            "popularity_min",
        }
        # The features join is asked for only by the predicates that read it.
        assert "LEFT JOIN track_features tf" in fragment.tf_join

    def test_no_filter_is_no_fragment(self) -> None:
        fragment = queries.track_filter_sql(None)
        assert not fragment.active
        assert fragment.where == ""
        assert fragment.params == {}
        assert fragment.tf_join == ""
        assert not queries.track_filter_sql(_filters()).active

    def test_the_predicates_are_intersected_and_never_unioned(self) -> None:
        """D-4's acceptance: two filters narrow, they do not widen.

        The fragment is a conjunction — ``AND`` between the clauses and no ``OR``
        anywhere — so the result set of two filters is the intersection.  The live
        half of this claim (the count, against sets derived independently) is in
        ``tests/test_track_filters.py``.
        """
        fragment = queries.track_filter_sql(_filters(bpm_min="120", genre="jazz rap"))
        assert " AND " in fragment.where
        assert " OR " not in fragment.where.upper()

    def test_a_mood_the_mood_map_cannot_draw_is_refused(self) -> None:
        """A mood outside the four quadrants is not a filter this SQL can express.

        ``resolve_track_filters`` drops such a value before it can be applied, so
        the statement's own refusal is what a hand-built set meets.
        """
        with pytest.raises(ValueError):
            queries.track_filter_sql(TrackFilters(mood="Ecstatic"))

    def test_a_release_filter_is_refused_while_the_column_is_absent(self) -> None:
        """The missing column fails loudly here rather than filtering nothing.

        ``resolve_track_filters`` never lets a release filter into ``applied`` while
        the flag is off, so this shape can only be built by hand — and a hand-built
        one must not reach the database as a no-op.
        """
        assert queries.RELEASE_DATE_COLUMN_AVAILABLE is False
        assert "year" in resolve_track_filters({"year": "1994"}).unavailable
        with pytest.raises(ValueError):
            queries.track_filter_sql(TrackFilters(year=1994))

    def test_the_release_predicates_are_ready_for_the_day_the_column_lands(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(queries, "RELEASE_DATE_COLUMN_AVAILABLE", True)
        fragment = queries.track_filter_sql(TrackFilters(decade=1990, year=1994))
        # Two predicates per period filter — a half-open range, both ends cast —
        # and the year and the decade intersect rather than replacing one another.
        assert fragment.where.count("t.release_date") == 4
        assert fragment.params["release_year_from"].year == 1994
        assert fragment.params["release_decade_from"].year == 1990
        assert fragment.params["release_decade_to"].year == 2000


class TestFilteredStatements:
    """The three statements a filter can reach, and the one-scan rule they keep."""

    def test_the_playlist_page_and_its_count_share_the_fragment(self) -> None:
        filters = _filters(bpm_min="120", bpm_max="149")
        where = queries.track_filter_sql(filters).where
        page = re.sub(
            r"\s+", " ", str(queries.playlist_tracks_page(7, filters=filters))
        )
        count = re.sub(
            r"\s+",
            " ",
            str(queries.playlist_filtered_track_count(7, filters)),
        )
        assert where in page
        assert where in count
        assert "LEFT JOIN track_features tf" in page
        assert "LEFT JOIN track_features tf" in count
        assert (
            str(queries.playlist_filtered_track_count(7, filters)).count(
                "JOIN track_features"
            )
            == 1
        )

    def test_an_unfiltered_playlist_page_is_unchanged(self) -> None:
        plain = str(queries.playlist_tracks_page(7))
        assert str(queries.playlist_tracks_page(7, filters=None)) == plain
        assert str(queries.playlist_tracks_page(7, filters=_filters())) == plain
        assert "track_features" not in plain

    def test_the_filtered_count_refuses_an_empty_set(self) -> None:
        with pytest.raises(ValueError):
            queries.playlist_filtered_track_count(7, _filters())
        with pytest.raises(ValueError):
            queries.playlist_filtered_track_count(7, None)

    def test_the_library_grid_narrows_through_one_matching_cte(self) -> None:
        sql = str(queries.library_grid(filters=_filters(bpm_min="100")))
        assert sql.count("matching AS (") == 1
        assert "SELECT DISTINCT pt.playlist_id AS playlist_id" in sql
        assert "JOIN matching m ON m.playlist_id = p.id" in sql
        counts = str(queries.library_counts(filters=_filters(bpm_min="100")))
        assert counts.count("matching AS (") == 1
        assert "JOIN matching m ON m.playlist_id = p.id" in counts

    def test_an_unfiltered_library_grid_keeps_its_single_scan(self) -> None:
        """D-1's one ``playlist_tracks`` scan, and no CTE, when nothing is filtered.

        D-1's own module asserts this too; it is repeated here because D-4 is the
        item that could have broken it.
        """
        for stmt in (queries.library_grid(), queries.library_counts()):
            assert "matching AS (" not in str(stmt)
            assert str(stmt).count("FROM playlist_tracks") == 1
        assert str(queries.library_grid(filters=_filters())) == str(
            queries.library_grid()
        )

    @given(
        playlist_id=positive_ints,
        bpm=integers(min_value=0, max_value=400),
    )
    @settings(max_examples=20)
    def test_a_filtered_statement_is_pure(self, playlist_id: int, bpm: int) -> None:
        filters = _filters(bpm_min=str(bpm))
        page = str(queries.playlist_tracks_page(playlist_id, filters=filters))
        assert str(queries.playlist_tracks_page(playlist_id, filters=filters)) == page
        first = str(queries.library_grid(filters=filters))
        assert str(queries.library_grid(filters=filters)) == first


class TestGenreTags:
    """``genre_tags`` — D-4's chips come from the tags the library holds."""

    def test_it_explodes_the_artists_own_genre_array(self) -> None:
        stmt = queries.genre_tags()
        _assert_textclause(stmt, "SELECT")
        sql = re.sub(r"\s+", " ", str(stmt))
        assert "jsonb_array_elements_text" in sql
        assert "COALESCE(a.genres, '[]'::jsonb)" in sql
        assert "GROUP BY genre_tag.tag" in sql
        # Most-carried first, then the tag itself: a total order, so two pages of
        # chips cannot disagree about which eight tags are the top eight.
        assert "ORDER BY artists DESC, tag" in sql

    def test_the_limit_is_the_single_bound_parameter(self) -> None:
        stmt = queries.genre_tags(limit=5)
        assert set(stmt._bindparams) == {"limit"}
        assert stmt._bindparams["limit"].value == 5

    def test_it_is_pure(self) -> None:
        assert str(queries.genre_tags(limit=3)) == str(queries.genre_tags(limit=3))


# ---------------------------------------------------------------------------# The playback history and the track-context builders (C-5)


class TestRecentPlays:
    """``get_recent_plays`` — keyset paging over ``(ts, id)``."""

    def test_returns_textclause_ordered_newest_first(self) -> None:
        stmt = queries.get_recent_plays()
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt).upper()
        assert "ORDER BY LH.TS DESC, LH.ID DESC" in sql
        # the pair is the cursor: ts is not unique, so the id is part of the order
        assert "(LH.TS, LH.ID) <" in sql
        # a row with no track has no name to render
        assert "LH.TRACK_ID IS NOT NULL" in sql

    def test_the_first_page_carries_no_cursor(self) -> None:
        stmt = queries.get_recent_plays()
        assert set(stmt._bindparams) == {"limit", "before_ts", "before_id"}
        assert stmt._bindparams["limit"].value == queries.PLAYBACK_HISTORY_LIMIT_DEFAULT
        assert stmt._bindparams["before_ts"].value is None
        assert stmt._bindparams["before_id"].value is None
        # NULL is handled by the guard, not by the comparison's NULL semantics
        assert "IS NULL" in str(stmt).upper()

    @given(limit=small_ints)
    @settings(max_examples=20)
    def test_the_limit_is_bound_not_interpolated(self, limit: int) -> None:
        stmt = queries.get_recent_plays(limit=limit)
        assert stmt._bindparams["limit"].value == limit
        assert "LIMIT :LIMIT" in str(stmt).upper()

    def test_the_cursor_is_the_last_row_already_delivered(self) -> None:
        stmt = queries.get_recent_plays(
            before_ts="2026-09-28T10:00:00+02:00", before_id=4711
        )
        assert stmt._bindparams["before_ts"].value == "2026-09-28T10:00:00+02:00"
        assert stmt._bindparams["before_id"].value == 4711

    def test_it_is_pure(self) -> None:
        first = str(queries.get_recent_plays(limit=7))
        assert str(queries.get_recent_plays(limit=7)) == first


class TestSessionPlays:
    """``get_session_plays`` — one listening session's plays, in order (C-10)."""

    def test_returns_textclause_selecting_the_history_s_own_row(self) -> None:
        stmt = queries.get_session_plays()
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt)
        # The rows *are* the history's rows: the same projection /history renders.
        assert queries._PLAY_ROW_COLUMNS in sql
        assert "JOIN TRACKS" in sql.upper()

    def test_it_is_cut_by_the_shared_island_rule(self) -> None:
        """The session CTEs are interpolated, not restated (C-10's definition)."""
        sql = str(queries.get_session_plays())
        assert "flagged AS (" in sql and "numbered AS (" in sql
        assert "SUM(starts) OVER (ORDER BY ts, id) AS session_id" in sql
        assert (
            "ts - prev_ts > (:gap_minutes * INTERVAL '1 minute')" in sql
        )  # the one threshold

    def test_the_pause_that_ends_a_session_is_strictly_longer(self) -> None:
        islands = queries.SESSION_ISLAND_CTES
        assert "> (:gap_minutes * INTERVAL '1 minute')" in islands
        assert ">= (:gap_minutes" not in islands

    def test_the_session_is_named_by_its_start_instant(self) -> None:
        sql = str(queries.get_session_plays()).upper()
        assert "HAVING MIN(TS) = CAST(:STARTED_AT AS TIMESTAMPTZ)" in sql

    def test_the_plays_keep_the_order_they_were_heard_in(self) -> None:
        sql = str(queries.get_session_plays()).upper()
        assert "ORDER BY LH.TS, LH.ID" in sql
        assert "LIMIT :LIMIT" in sql

    def test_the_repeat_count_is_per_track_inside_the_session(self) -> None:
        sql = str(queries.get_session_plays()).upper()
        assert "COUNT(*) OVER (PARTITION BY LH.TRACK_ID)" in sql
        assert "REPEATS_IN_SESSION" in sql

    def test_it_is_pure(self) -> None:
        assert str(queries.get_session_plays()) == str(queries.get_session_plays())


class TestTrackContextBuilders:
    """``get_track_header`` / ``get_track_audio_features`` / ``get_track_play_history``."""

    def test_the_header_counts_every_play_all_time(self) -> None:
        stmt = queries.get_track_header(track_id=26)
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt).upper()
        # "how much have I played this" is not a window: the total_plays
        # subquery must carry no period predicate of any kind.
        total_plays = sql.split("AS TOTAL_PLAYS", 1)[0].rsplit("SELECT COUNT(*)", 1)[-1]
        assert "INTERVAL" not in total_plays
        assert "WHERE LH.TS" not in total_plays
        assert "COALESCE(A.NAME, '(UNKNOWN)')" in sql
        assert stmt._bindparams["track_id"].value == 26

    @given(track_id=positive_ints)
    @settings(max_examples=20)
    def test_a_track_id_is_bound_as_an_int(self, track_id: int) -> None:
        # a query string arrives as text; the builder is the boundary
        for builder in (
            lambda value: queries.get_track_header(track_id=value),
            lambda value: queries.get_track_audio_features(track_id=value),
            lambda value: queries.get_track_play_history(track_id=value),
        ):
            stmt = builder(str(track_id))  # type: ignore[arg-type]
            assert stmt._bindparams["track_id"].value == track_id

    def test_the_audio_features_project_the_twelve_columns(self) -> None:
        stmt = queries.get_track_audio_features(track_id=26)
        _assert_textclause(stmt, "FROM TRACK_FEATURES")
        sql = str(stmt).lower()
        for column in (
            "danceability",
            "energy",
            "loudness",
            "speechiness",
            "acousticness",
            "instrumentalness",
            "liveness",
            "valence",
            "tempo",
            "key",
            "mode",
            "time_signature",
        ):
            assert column in sql, column

    def test_the_play_history_is_the_history_narrowed_to_one_track(self) -> None:
        """The two surfaces render the same rows in the same order."""
        history = str(queries.get_track_play_history(track_id=26))
        recent = str(queries.get_recent_plays())
        assert queries._PLAY_ROW_COLUMNS in history
        assert queries._PLAY_ROW_COLUMNS in recent
        assert "ORDER BY lh.ts DESC, lh.id DESC" in history
        assert "ORDER BY lh.ts DESC, lh.id DESC" in recent
        assert "lh.track_id = :track_id" in history

    @given(track_id=positive_ints, limit=small_ints)
    @settings(max_examples=20)
    def test_both_arguments_are_bound(self, track_id: int, limit: int) -> None:
        stmt = queries.get_track_play_history(track_id=track_id, limit=limit)
        assert stmt._bindparams["track_id"].value == track_id
        assert stmt._bindparams["limit"].value == limit

    def test_the_default_limits_are_the_pages_own_constants(self) -> None:
        assert (
            queries.get_track_play_history(track_id=26)._bindparams["limit"].value
            == queries.TRACK_CONTEXT_HISTORY_LIMIT
        )
        assert (
            queries.get_related_memories("a", "b")._bindparams["limit"].value
            == queries.TRACK_CONTEXT_MEMORY_LIMIT
        )


class TestTheLyricsLookup:
    """``get_track_lyrics_lookup`` — one track's provider signature (F-4)."""

    def test_it_projects_the_four_fields_of_the_signature(self) -> None:
        stmt = queries.get_track_lyrics_lookup(track_id=26)
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt).lower()
        for column in ("track_name", "artist_name", "album_name", "duration_ms"):
            assert column in sql, column
        # The album is a LEFT JOIN: a track with no album row is still a track
        # whose lyric can be searched for by name.
        assert "left join albums al on al.id = t.album_id" in sql
        assert "where t.id = :track_id" in sql

    @given(track_id=positive_ints)
    @settings(max_examples=20)
    def test_a_track_id_is_bound_as_an_int(self, track_id: int) -> None:
        stmt = queries.get_track_lyrics_lookup(track_id=str(track_id))
        assert stmt._bindparams["track_id"].value == track_id

    @given(track_id=positive_ints)
    @settings(max_examples=20)
    def test_it_is_pure(self, track_id: int) -> None:
        first = str(queries.get_track_lyrics_lookup(track_id))
        assert str(queries.get_track_lyrics_lookup(track_id)) == first


class TestRelatedMemories:
    """``get_related_memories`` — a best-effort text match, escaped."""

    def test_returns_textclause_matching_name_or_artist(self) -> None:
        stmt = queries.get_related_memories("Song", "Artist")
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt).upper()
        assert sql.count("ILIKE") == 2
        assert sql.count("ESCAPE") == 2
        assert "ORDER BY CREATED_AT DESC, ID DESC" in sql

    def test_both_patterns_are_escaped_and_wrapped(self) -> None:
        stmt = queries.get_related_memories("50%", "A_B")
        assert set(stmt._bindparams) == {"track_pattern", "artist_pattern", "limit"}
        assert (
            stmt._bindparams["track_pattern"].value == f"%{queries._like_term('50%')}%"
        )
        assert (
            stmt._bindparams["artist_pattern"].value == f"%{queries._like_term('A_B')}%"
        )

    def test_a_missing_name_is_safe(self) -> None:
        """Empty and absent names both degrade to "matches anything"."""
        for empty in ("", None):
            stmt = queries.get_related_memories(empty, empty)  # type: ignore[arg-type]
            assert stmt._bindparams["track_pattern"].value == "%%"
            assert stmt._bindparams["artist_pattern"].value == "%%"

    @given(term=wildcard_text)
    @settings(max_examples=50)
    def test_a_name_cannot_widen_the_match(self, term: str) -> None:
        stmt = queries.get_related_memories(term, term)
        assert _unescaped_wildcards(_bound_str(stmt, "track_pattern")) == 2
        assert _unescaped_wildcards(_bound_str(stmt, "artist_pattern")) == 2

    def test_it_is_pure(self) -> None:
        first = str(queries.get_related_memories("a", "b"))
        assert str(queries.get_related_memories("a", "b")) == first


# ---------------------------------------------------------------------------
# The artist's own page (C-6): the header, the window and its top tracks
# ---------------------------------------------------------------------------


class TestArtistContextBuilders:
    """``get_artist_header`` / ``get_artist_window`` / ``get_artist_top_tracks``."""

    def test_the_header_counts_every_play_all_time(self) -> None:
        """*"How much have I played this artist"* is not a window.

        The leaderboard row that links here is a windowed number, so the lifetime
        aggregate must carry no period predicate: one that inherited the window
        would silently report the same figure twice under two labels.
        """
        stmt = queries.get_artist_header(artist_id=13185)
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt).upper()
        lifetime = sql.split("AS TOTAL_PLAYS", 1)[0].rsplit("LEFT JOIN LATERAL", 1)[-1]
        assert "INTERVAL" not in lifetime
        assert "WHERE LH.TS" not in lifetime
        # One row even for an artist nobody has played, so the page can say so.
        assert "LEFT JOIN LATERAL" in sql
        assert "COALESCE(LIFETIME.PLAYS, 0) AS TOTAL_PLAYS" in sql
        # The genre tags are the query's own, ordered so a badge list is stable.
        assert "STRING_AGG(G.GENRE, ', ' ORDER BY G.GENRE)" in sql
        assert stmt._bindparams["artist_id"].value == 13185

    def test_the_window_and_the_track_list_name_the_same_window(self) -> None:
        window = str(queries.get_artist_window(artist_id=1, period_days=90))
        tracks = str(queries.get_artist_top_tracks(artist_id=1, period_days=90))
        for sql in (window, tracks):
            assert "t.artist_id = :artist_id" in sql
            assert "lh.ts >= COALESCE(CAST(:data_anchor AS DATE)" in sql
            assert ":period_days AS period_days" in sql
        # The artist page's numbers and its list come from one window, so the
        # heading over both is true of both.
        assert "COUNT(DISTINCT lh.track_id) AS tracks" in window
        assert "ORDER BY plays DESC, t.name ASC" in tracks

    @given(artist_id=positive_ints)
    @settings(max_examples=50)
    def test_an_artist_id_is_bound_as_an_int(self, artist_id: int) -> None:
        # a URL path segment arrives as text; the builder is the boundary
        for builder in (
            lambda value: queries.get_artist_header(artist_id=value),
            lambda value: queries.get_artist_window(artist_id=value),
            lambda value: queries.get_artist_top_tracks(artist_id=value),
        ):
            stmt = builder(str(artist_id))
            assert stmt._bindparams["artist_id"].value == artist_id

    @given(artist_id=positive_ints, period_days=positive_ints, limit=small_ints)
    @settings(max_examples=50)
    def test_every_argument_is_bound_not_interpolated(
        self, artist_id: int, period_days: int, limit: int
    ) -> None:
        stmt = queries.get_artist_top_tracks(
            artist_id=artist_id, period_days=period_days, limit=limit
        )
        _assert_textclause(stmt, "LIMIT :limit")
        assert stmt._bindparams["artist_id"].value == artist_id
        assert stmt._bindparams["period_days"].value == period_days
        assert stmt._bindparams["limit"].value == limit

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_the_window_travels_on_the_row_as_well_as_in_the_predicate(
        self, period_days: int
    ) -> None:
        """C-2's evidence rule, on the artist page's own numbers."""
        for stmt in (
            queries.get_artist_window(artist_id=7, period_days=period_days),
            queries.get_artist_top_tracks(artist_id=7, period_days=period_days),
        ):
            assert stmt._bindparams["period_days"].value == period_days
            assert ":period_days AS period_days" in str(stmt)

    @given(period_days=positive_ints)
    @settings(max_examples=20)
    def test_no_artist_query_reads_the_wall_clock(self, period_days: int) -> None:
        """The dataset stops in the past: a NOW() window answers with nothing."""
        for stmt in (
            queries.get_artist_header(artist_id=7),
            queries.get_artist_window(artist_id=7, period_days=period_days),
            queries.get_artist_top_tracks(artist_id=7, period_days=period_days),
        ):
            sql = str(stmt).upper()
            for wall_clock in ("NOW()", "CURRENT_DATE", "CURRENT_TIMESTAMP"):
                assert wall_clock not in sql, wall_clock

    def test_the_default_track_limit_is_the_pages_own_constant(self) -> None:
        stmt = queries.get_artist_top_tracks(artist_id=7)
        assert stmt._bindparams["limit"].value == queries.ARTIST_CONTEXT_TRACK_LIMIT

    @given(artist_id=positive_ints)
    @settings(max_examples=20)
    def test_each_builder_is_pure(self, artist_id: int) -> None:
        first = str(queries.get_artist_header(artist_id=artist_id))
        assert str(queries.get_artist_header(artist_id=artist_id)) == first
        window = str(queries.get_artist_window(artist_id=artist_id))
        assert str(queries.get_artist_window(artist_id=artist_id)) == window


# ---------------------------------------------------------------------------
# Time machine / anniversaries and the rediscovery queue (C-11)
# ---------------------------------------------------------------------------


class TestTimeMachineBuilders:
    """``get_data_anchor`` / the two anniversary reads / ``get_rediscovery_queue``.

    C-11's three reads are bounded by the *data*, so what is property-tested
    here is the shape of that bound: the year span comes from
    ``listening_history``'s own extent, the anniversary is built with the
    ``LEAST`` clamp that keeps 29 February legal in a common year, and the
    threshold the queue filters on is a bound parameter rather than a clock.
    """

    def test_the_anchor_is_the_newest_play_in_the_data(self) -> None:
        stmt = queries.get_data_anchor()
        _assert_textclause(stmt, "MAX(TS)::DATE")
        _assert_textclause(stmt, "FROM listening_history")
        assert "CURRENT_DATE" not in str(stmt).upper()

    @given(on_month=integers(min_value=1, max_value=12), on_day=small_ints)
    @settings(max_examples=25)
    def test_the_year_rows_span_the_histories_own_years(
        self, on_month: int, on_day: int
    ) -> None:
        stmt = get_anniversary_windows(on_month=on_month, on_day=on_day)
        _assert_textclause(stmt, "generate_series")
        # One row per year, and the years are the data's — not the caller's.
        _assert_textclause(stmt, "EXTRACT(YEAR FROM MIN(ts))")
        _assert_textclause(stmt, "EXTRACT(YEAR FROM MAX(ts))")
        # Every year is a LEFT JOIN: a year with no play is a row of zeros, not
        # a missing year.
        _assert_textclause(stmt, "LEFT JOIN listening_history")
        _assert_textclause(stmt, "AS distinct_tracks")
        assert stmt._bindparams["on_month"].value == on_month
        assert stmt._bindparams["on_day"].value == on_day
        assert stmt._bindparams["window_days"].value == (
            queries.TIME_MACHINE_WINDOW_DEFAULT
        )

    @given(window_days=integers(min_value=0, max_value=queries.TIME_MACHINE_WINDOW_MAX))
    @settings(max_examples=20)
    def test_the_window_is_a_bound_parameter(self, window_days: int) -> None:
        stmt = get_anniversary_windows(on_month=2, on_day=29, window_days=window_days)
        assert stmt._bindparams["window_days"].value == window_days
        # The clamp, in SQL: ``make_date(year, 2, 29)`` raises in a common year.
        _assert_textclause(stmt, "LEAST(")
        _assert_textclause(stmt, "INTERVAL '1 month' - INTERVAL '1 day'")

    def test_the_plays_are_capped_per_year_inside_the_read(self) -> None:
        stmt = get_anniversary_plays(on_month=6, on_day=15, per_year_limit=10)
        _assert_textclause(stmt, "ROW_NUMBER()")
        _assert_textclause(stmt, "PARTITION BY w.year")
        _assert_textclause(stmt, "AS anniversary_year")
        # The cap is a ``LIMIT`` inside the per-year ``LATERAL`` — not a slice in
        # Python, and not a rank filter over a join that has already read every
        # play in the windows.  This shape walks the ``ts`` index once per year
        # and stops after ``per_year_limit`` rows; the other one read the whole
        # history (see the query's own docstring for the measurement).
        _assert_textclause(stmt, "CROSS JOIN LATERAL")
        _assert_textclause(stmt, "ORDER BY lh0.ts DESC, lh0.id DESC")
        _assert_textclause(stmt, "LIMIT CAST(:per_year_limit AS int)")
        assert stmt._bindparams["per_year_limit"].value == 10
        # A play whose track is gone has no row to render, exactly as the history
        # page decides it.
        assert "LH0.TRACK_ID IS NOT NULL" in str(stmt).upper()

    @given(limit=small_ints)
    @settings(max_examples=20)
    def test_the_queue_filters_on_the_bound_cutoff(self, limit: int) -> None:
        cutoff = date(2021, 9, 28)
        stmt = get_rediscovery_queue(cutoff=cutoff, limit=limit)
        _assert_textclause(stmt, "HAVING MAX(lh.ts) <= CAST(:cutoff AS timestamptz)")
        _assert_textclause(stmt, "ORDER BY played.last_played_at ASC")
        # The threshold is the caller's: no clock decides who is overdue.
        assert "CURRENT_DATE" not in str(stmt).upper()
        assert "NOW()" not in str(stmt).upper()
        assert stmt._bindparams["cutoff"].value == cutoff
        assert stmt._bindparams["limit"].value == limit

    def test_both_anniversary_reads_share_the_one_window_definition(self) -> None:
        """The year rows and the plays inside them cannot drift apart."""
        assert queries._ANNIVERSARY_WINDOW_CTE in str(get_anniversary_windows(6, 15, 3))
        assert queries._ANNIVERSARY_WINDOW_CTE in str(
            get_anniversary_plays(6, 15, 3, 10)
        )

    def test_a_caller_may_not_ask_for_an_unbounded_queue(self) -> None:
        """The read is paged by a bound limit like every other list here."""
        assert get_rediscovery_queue(cutoff=date(2021, 9, 28))._bindparams[
            "limit"
        ].value == (queries.REDISCOVERY_LIMIT_DEFAULT)

    def test_each_builder_is_pure(self) -> None:
        for first, again in (
            (get_anniversary_windows(6, 15, 3), get_anniversary_windows(6, 15, 3)),
            (get_anniversary_plays(6, 15, 3, 10), get_anniversary_plays(6, 15, 3, 10)),
            (get_data_anchor(), get_data_anchor()),
            (
                get_rediscovery_queue(date(2021, 9, 28), 25),
                get_rediscovery_queue(date(2021, 9, 28), 25),
            ),
        ):
            assert str(again) == str(first)


# The artist discography (E-3): the picker, the header and the whole list
# ---------------------------------------------------------------------------


class TestDiscographyBuilders:
    """``discography_artists`` / ``discography_header`` / ``discography_tracks``."""

    def test_the_picker_only_offers_artists_the_catalogue_holds(self) -> None:
        """An inner join on the catalogue, so a name with no tracks is absent.

        The picker's whole promise is that choosing a row produces a list, so
        the group-by over ``tracks`` is a join and not a filter applied later.
        """
        stmt = queries.discography_artists()
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt)
        assert "JOIN catalogue cat ON cat.artist_id = a.id" in sql
        assert "count(*)      AS tracks" in sql
        assert "count(DISTINCT t.album_id) AS albums" in sql
        assert "WHERE t.artist_id IS NOT NULL" in sql
        # Most played first, then a stable name/id tail so paging cannot shuffle.
        assert "ORDER BY COALESCE(heard.plays, 0) DESC, a.name ASC, a.id ASC" in sql
        assert (
            stmt._bindparams["limit"].value == queries.DISCOGRAPHY_ARTIST_LIMIT_DEFAULT
        )

    def test_the_picker_limit_is_a_ceiling_not_a_promise(self) -> None:
        """Whatever a caller asks for, the catalogue is not handed over whole."""
        for asked in (0, -5, 1, queries.DISCOGRAPHY_ARTIST_LIMIT_MAX, 10**9):
            stmt = queries.discography_artists(limit=asked)
            assert stmt._bindparams["limit"].value == min(
                max(asked, 1), queries.DISCOGRAPHY_ARTIST_LIMIT_MAX
            )
        # The name filter binds a *pattern*; an empty one binds nothing at all.
        assert queries.discography_artists()._bindparams.get("pattern") is None
        assert (
            queries.discography_artists(query="   ")._bindparams.get("pattern") is None
        )

    @given(term=wildcard_text)
    @settings(max_examples=50)
    def test_a_typed_name_cannot_widen_the_match(self, term: str) -> None:
        """E-3's name filter escapes like every other LIKE in this module."""
        pattern = queries.discography_artists(query=term)._bindparams.get("pattern")
        if pattern is None:
            assert term.strip() == ""
            return
        assert str(pattern.value) == f"%{queries._like_term(term.strip())}%"
        # The wrapper's own two wildcards, and nothing the term contributed.
        assert _unescaped_wildcards(str(pattern.value)) == 2

    @given(artist_id=positive_ints, limit=small_ints)
    @settings(max_examples=50)
    def test_every_argument_is_bound_not_interpolated(
        self, artist_id: int, limit: int
    ) -> None:
        # a URL path segment arrives as text; the builders are the boundary
        header = queries.discography_header(artist_id=str(artist_id))
        tracks = queries.discography_tracks(artist_id=str(artist_id), limit=limit)
        for stmt in (header, tracks):
            assert stmt._bindparams["artist_id"].value == artist_id
        assert tracks._bindparams["limit"].value == limit
        _assert_textclause(tracks, "LIMIT :limit")
        _assert_textclause(tracks, ":limit                      AS row_limit")

    def test_the_header_counts_the_catalogue_without_a_limit(self) -> None:
        """The heading's numbers are the artist's, never the page's."""
        sql = str(queries.discography_header(artist_id=1))
        assert "t.artist_id = a.id" in sql
        assert "count(*) FILTER (WHERE t.album_id IS NULL)" in sql
        assert "COALESCE(sum(t.duration_ms), 0)" in sql
        assert "LIMIT" not in sql.upper()
        # One row for an artist nobody has played, so the page can say "never".
        assert "LEFT JOIN LATERAL" in sql
        assert "COALESCE(heard.plays, 0)" in sql

    def test_the_list_count_survives_the_limit(self) -> None:
        """The truncation is stated from one statement, not a second count."""
        sql = str(queries.discography_tracks(artist_id=1, limit=2))
        assert "count(*) OVER ()" in sql
        assert "WHERE t.artist_id = :artist_id" in sql
        assert "LIMIT :limit" in sql
        # The window (the true total) is in the same SELECT as the limited rows.
        assert sql.index("count(*) OVER ()") < sql.index("LIMIT :limit")

    def test_the_order_clause_is_the_tuple_the_page_reads(self) -> None:
        """One rule: the statement, the sentence and the tests share the tuple."""
        for has_release_date in (False, True):
            clause = queries.discography_order_clause(has_release_date)
            assert clause == ", ".join(queries.discography_order_keys(has_release_date))
            sql = str(
                queries.discography_tracks(
                    artist_id=1, has_release_date=has_release_date
                )
            )
            assert f"ORDER BY {clause}" in sql
        # The key this catalogue does not have is the *leading* one: without a
        # release date the rule is the full rule with that key dropped, not a
        # different rule invented for the shortfall.
        full = queries.discography_order_keys(True)
        assert queries.discography_order_keys(False) == full[1:]
        assert queries.ALBUM_RELEASE_DATE_AVAILABLE is False

    def test_the_album_key_sorts_albumless_tracks_last(self) -> None:
        """Stated behaviour, not an accident of NULL ordering."""
        sql = str(queries.discography_tracks(artist_id=1, has_release_date=False))
        assert "ORDER BY al.name ASC, t.id ASC" in sql
        # Under the release-date rule the same NULLS LAST rule applies to it,
        # and the album-name key is still there for the albums that tie.
        full = str(queries.discography_tracks(artist_id=1, has_release_date=True))
        assert "al.release_date ASC NULLS LAST" in full
        assert "al.release_date ASC NULLS LAST, al.name ASC, t.id ASC" in full

    def test_the_marks_are_three_different_sources(self) -> None:
        """Owned, liked and played are three tables, never one proxying another."""
        sql = str(queries.discography_tracks(artist_id=1))
        assert "(st.track_id IS NOT NULL)   AS liked" in sql
        assert "LEFT JOIN saved_tracks st ON st.track_id = t.id" in sql
        assert "(ot.track_id IS NOT NULL)   AS owned" in sql
        assert "FROM playlist_tracks pt" in sql
        assert "LEFT JOIN followed_playlists f ON f.playlist_id = pt.playlist_id" in sql
        assert "COALESCE(plays.plays, 0)    AS plays" in sql
        assert "FROM listening_history lh" in sql
        # "Played" carries its evidence: when, and how often.
        assert "min(lh.ts)  AS first_played_at" in sql
        assert "max(lh.ts)  AS last_played_at" in sql
        assert "al.spotify_uri              AS album_spotify_uri" in sql
        assert "(sa.album_id IS NOT NULL)   AS album_saved" in sql
        assert "LEFT JOIN saved_albums sa ON sa.album_id = t.album_id" in sql

    @given(artist_id=positive_ints)
    @settings(max_examples=20)
    def test_no_discography_query_reads_the_wall_clock(self, artist_id: int) -> None:
        """The list is the catalogue's, not a window ending today."""
        for stmt in (
            queries.discography_artists(),
            queries.discography_header(artist_id=artist_id),
            queries.discography_tracks(artist_id=artist_id),
        ):
            sql = str(stmt).upper()
            for wall_clock in (
                "NOW()",
                "CURRENT_DATE",
                "CURRENT_TIMESTAMP",
                "INTERVAL",
            ):
                assert wall_clock not in sql, wall_clock

    def test_no_discography_query_leaves_the_database(self) -> None:
        """E-3's first acceptance criterion, at the SQL level.

        "The list comes from our own tables, not from N API calls": not one
        statement here can reach a network — no endpoint, no URL, no function
        that would issue a request.
        """
        for stmt in (
            queries.discography_artists(),
            queries.discography_header(artist_id=1),
            queries.discography_tracks(artist_id=1),
        ):
            sql = str(stmt).lower()
            assert "http" not in sql
            assert "spotify.com" not in sql
            for egress in ("dblink", "postgres_fdw", "http_get"):
                assert egress not in sql
        # And the tables it reads are the ones the surface claims to read.
        sql = str(queries.discography_tracks(artist_id=1))
        for table in ("tracks", "albums", "playlist_tracks", "listening_history"):
            assert f"FROM {table}" in sql or f"JOIN {table} " in sql, table

    @given(artist_id=positive_ints)
    @settings(max_examples=20)
    def test_each_builder_is_pure(self, artist_id: int) -> None:
        for builder in (
            lambda: queries.discography_artists(),
            lambda: queries.discography_header(artist_id=artist_id),
            lambda: queries.discography_tracks(artist_id=artist_id),
        ):
            first = str(builder())
            assert str(builder()) == first


# ---------------------------------------------------------------------------
# C-12 · Year in review — one calendar year, named in the SQL that answers
# ---------------------------------------------------------------------------

#: Real zones, plus strings that would be dangerous if interpolated: a timezone
#: is a *value*, so the SQL must be identical whatever it says.
YEAR_TIMEZONES = sampled_from(
    [
        "UTC",
        "Europe/Stockholm",
        "America/New_York",
        "Australia/Sydney",
        "UTC'; DROP TABLE listening_history; --",
        "",
    ]
)

#: Years a review can be asked for (1900–2100: everything a four-digit request
#: can plausibly mean).  Nothing here is promised by the app — the *data* decides
#: which years hold listening.
_YEARS = integers(min_value=1900, max_value=2100)


class TestTheYearReviewBuilders:
    """C-12: every statement for a reviewed year carries that year's own name."""

    @given(year=_YEARS, tz=YEAR_TIMEZONES)
    @settings(max_examples=25)
    def test_the_totals_name_their_own_year(self, year: int, tz: str) -> None:
        stmt = queries.get_year_review_totals(year, tz)
        assert isinstance(stmt, TextClause)
        assert stmt._bindparams["year"].value == year
        assert stmt._bindparams["tz"].value == tz
        # The year travels on the row, so a caller can check which year a
        # number came from without re-reading the request.
        assert ":year AS year" in str(stmt)

    @given(year=_YEARS, tz=YEAR_TIMEZONES)
    @settings(max_examples=25)
    def test_the_window_is_the_local_half_open_year(self, year: int, tz: str) -> None:
        for stmt in (
            queries.get_year_review_totals(year, tz),
            queries.get_year_review_months(year, tz),
            queries.get_year_review_top_artists(year, tz),
            queries.get_year_review_top_tracks(year, tz),
            queries.get_year_review_top_genres(year, tz),
        ):
            sql = str(stmt)
            assert "lh.ts >= make_timestamptz(:year, 1, 1, 0, 0, 0, :tz)" in sql
            assert "lh.ts < make_timestamptz(:year + 1, 1, 1, 0, 0, 0, :tz)" in sql
            # A closed upper bound would double-count a play at New Year's
            # midnight; the exclusion is ``,<`` and never ``<=``.
            assert "<= make_timestamptz" not in sql

    @given(year=_YEARS, tz=YEAR_TIMEZONES, limit=integers(min_value=1, max_value=100))
    @settings(max_examples=25)
    def test_every_leaderboard_binds_the_year_and_its_limit(
        self, year: int, tz: str, limit: int
    ) -> None:
        for name in (
            "get_year_review_top_artists",
            "get_year_review_top_tracks",
            "get_year_review_top_genres",
        ):
            stmt = getattr(queries, name)(year, tz, limit)
            assert stmt._bindparams["year"].value == year
            assert stmt._bindparams["tz"].value == tz
            assert stmt._bindparams["limit"].value == limit

    @given(year=_YEARS, tz=YEAR_TIMEZONES)
    @settings(max_examples=25)
    def test_no_year_query_reads_the_wall_clock(self, year: int, tz: str) -> None:
        """A review is of a named year: nothing here can mean "so far"."""
        for stmt in (
            queries.get_year_review_index(tz),
            queries.get_year_review_totals(year, tz),
            queries.get_year_review_months(year, tz),
            queries.get_year_review_top_artists(year, tz),
            queries.get_year_review_top_tracks(year, tz),
            queries.get_year_review_top_genres(year, tz),
        ):
            sql = str(stmt).upper()
            for wall_clock in ("NOW()", "CURRENT_DATE", "CURRENT_TIMESTAMP"):
                assert wall_clock not in sql, wall_clock

    @given(year=_YEARS, tz=YEAR_TIMEZONES)
    @settings(max_examples=25)
    def test_the_timezone_stays_a_bind_parameter(self, year: int, tz: str) -> None:
        for stmt in (
            queries.get_year_review_index(tz),
            queries.get_year_review_totals(year, tz),
            queries.get_year_review_months(year, tz),
        ):
            sql = str(stmt)
            assert tz not in sql or tz == ""
            assert ":tz" in sql

    @given(year=_YEARS, tz=YEAR_TIMEZONES)
    @settings(max_examples=20)
    def test_each_builder_is_pure(self, year: int, tz: str) -> None:
        for builder, args in (
            (queries.get_year_review_index, (tz,)),
            (queries.get_year_review_totals, (year, tz)),
            (queries.get_year_review_months, (year, tz)),
            (queries.get_year_review_top_artists, (year, tz)),
            (queries.get_year_review_top_tracks, (year, tz)),
            (queries.get_year_review_top_genres, (year, tz)),
        ):
            first = str(builder(*args))
            assert str(builder(*args)) == first

    def test_the_index_is_one_row_per_year_of_the_plays_table(self) -> None:
        sql = str(queries.get_year_review_index("Europe/Stockholm"))
        assert "FROM listening_history lh" in sql
        assert "EXTRACT(YEAR FROM lh.ts AT TIME ZONE :tz)" in sql
        assert "GROUP BY 1" in sql
        assert "ORDER BY 1 DESC" in sql
        # The index answers for *every* year, so it has no year window at all.
        assert "make_timestamptz" not in sql

    def test_the_leaderboards_order_by_plays_and_then_stably(self) -> None:
        for name in (
            "get_year_review_top_artists",
            "get_year_review_top_tracks",
            "get_year_review_top_genres",
        ):
            sql = str(getattr(queries, name)(2024, "UTC"))
            assert "GROUP BY" in sql
            assert "ORDER BY" in sql
            assert "LIMIT :limit" in sql


# ---------------------------------------------------------------------------
# Completeness ratchet (I-3): no builder ships without property tests
# ---------------------------------------------------------------------------

#: Builders whose signature *requires* an argument, so the zero-argument sweep
#: below cannot call them.  Each has explicit tests above —
#: ``search_catalog`` and ``upsert_track_audio_features_stmt`` besides the
#: track-context three, ``get_related_memories``, C-6's artist three, D-2's
#: three playlist builders (a playlist id is the whole subject of each) and
#: C-11's two anniversary reads and its queue (a month/day is the window).
#: E-3's header and list (an artist id is the whole subject of those).
BUILDERS_REQUIRING_ARGUMENTS: frozenset[str] = frozenset(
    {
        "search_catalog",
        "upsert_track_audio_features_stmt",
        "get_related_memories",
        "discography_header",
        "discography_tracks",
        "get_track_audio_features",
        "get_track_header",
        "get_track_play_history",
        # F-4's lyrics lookup: the track whose lyric is being asked for is the
        # subject, and a lookup of no track is not a lookup.
        "get_track_lyrics_lookup",
        "get_artist_header",
        "get_artist_top_tracks",
        # C-12's year-scoped five: the *year* is the whole subject of each, and
        # a review of no particular year is not a thing this file can build.
        "get_year_review_totals",
        "get_year_review_months",
        "get_year_review_top_artists",
        "get_year_review_top_tracks",
        "get_year_review_top_genres",
        "get_artist_window",
        "playlist_header",
        "playlist_tracks_page",
        # D-5's two: the playlist whose rows are being edited is the subject, and
        # a studio read of no playlist is not a read this file can build.
        "playlist_edit_rows",
        "playlist_edit_source",
        "playlist_feature_averages",
        "playlist_play_coverage",
        "playlist_track_plays",
        "playlist_never_played",
        "playlist_tempo_distribution",
        "playlist_mood_distribution",
        "playlist_artist_concentration",
        "get_anniversary_windows",
        "get_anniversary_plays",
        "get_rediscovery_queue",
        "playlist_filtered_track_count",
        # E-2's two seed-shaped builders: a similarity list needs a track to be
        # similar *to*, so neither has a meaningful no-argument call.
        "similar_seed",
        "similar_tracks",
        # E-6's two: both are scoped by the ``sync_state`` source the ingest
        # writes, which is the category's own key rather than a literal here.
        "new_releases_for_followed_artists",
        "new_releases_state",
        # E-4's two genre-shaped builders: the tag is the whole subject of each,
        # and a genre playlist with no genre is not a thing this file can build.
        "genre_affinity_artists",
        "genre_playlist_candidates",
        # D-7's read: one playlist's rows with the liked/followed state a bulk
        # sync plans against.  A playlist id is the whole subject of it.
        "playlist_sync_rows",
        # E-5's two artist-shaped builders: the artist is the whole subject of
        # each, and an artist's unknown list with no artist is not a thing this
        # file can build.
        "unknown_artist_header",
        "unknown_artist_tracks",
        # D-8's read: one playlist's rows, with the spotify_uri a transfer needs.
        "playlist_export_rows",
        # D-3's two: both are scoped by the source's own vectors, so neither
        # has a meaningful no-argument call.
        "create_similar_source_tracks",
        "create_similar_candidates",
        # E-7's two: the session's pool is seeded by a track, and the skipped
        # artists are the ids the address already carries, so neither has a
        # meaningful no-argument call.
        "mood_dj_pool",
        "mood_dj_skipped_artists",
        # G-3's catalogue read: the three normalised lists a paste produces are
        # the whole subject of the statement, and a paste of nothing is not a
        # query this file can build.
        "setlist_catalogue_candidates",
    }
)

#: The ``sync_state`` source key the release category writes.  ``services/releases``
#: owns the string (``releases.SOURCE``); this file only needs a value to bind, and
#: spelling it here rather than importing a service into a builder test keeps the
#: two halves of the ratchet independent.
RELEASES_SOURCE = "new_releases"


#: Names the introspection must always find.  Without this the ratchet could go
#: vacuous — a change that made every return annotation a string would leave it
#: comparing two empty sets and passing.
_MUST_BE_FOUND: frozenset[str] = frozenset(
    {
        "get_top_artists",
        "get_mood_map",
        "get_tempo_breakdown",
        "search_catalog",
        "get_listening_streak",
    }
)


def _builders() -> set[str]:
    """Public ``TextClause`` builders ``spotify_ai.db.queries`` exports.

    ``update_track_audio_features`` is excluded on purpose: it *executes* a
    statement against a session, so it is a write, not something that can be
    property-tested offline.  Everything else that returns a ``TextClause`` is
    a builder and belongs in the ratchet below.
    """
    found: set[str] = set()
    for name, obj in vars(queries).items():
        if name.startswith("_") or not inspect.isfunction(obj):
            continue
        if getattr(obj, "__module__", "") != queries.__name__:
            continue
        if inspect.iscoroutinefunction(obj):
            continue
        annotation = inspect.signature(obj).return_annotation
        if annotation is TextClause or str(annotation).endswith("TextClause"):
            found.add(name)
    return found


def _builders_this_module_calls() -> set[str]:
    """The builders whose *call* appears in this file's source.

    Scanning the source rather than trusting a list is the point: a name that
    sits in a registry but is never exercised cannot make the ratchet green.
    """
    source = Path(__file__).read_text(encoding="utf-8")
    return {name for name in _builders() if f"{name}(" in source}


class TestSimilarSongsBuilders:
    """E-2's builders: the seed lookup, the ranked list and the coverage report.

    The behaviour lives in ``tests/test_similar_songs.py``; what this class adds
    is the *property* half every builder here must carry — a ``TextClause``, a
    bound parameter rather than an interpolated one, and purity under repetition
    — so the ratchet below can find each builder by name.
    """

    def test_every_builder_returns_a_textclause(self) -> None:
        for stmt in (
            queries.similar_seed(7),
            queries.similar_tracks(7),
            queries.most_played_seed_tracks(),
            queries.vibe_vector_coverage(),
        ):
            _assert_textclause(stmt, "SELECT")

    def test_the_seed_id_is_always_a_bound_parameter(self) -> None:
        seed = queries.similar_seed(7)
        assert ":track_id" in str(seed)
        assert seed._bindparams["track_id"].value == 7

        stmt = queries.similar_tracks(7)
        assert stmt._bindparams["seed_track_id"].value == 7
        assert stmt._bindparams["limit"].value == queries.SIMILAR_DEFAULT_LIMIT

    def test_the_seed_is_excluded_from_its_own_list(self) -> None:
        sql = re.sub(r"\s+", " ", str(queries.similar_tracks(7)))
        assert "t.id <> :seed_track_id" in sql

    def test_a_mood_is_a_predicate_before_the_ranking(self) -> None:
        """``ANY`` binds nothing; a mood adds its own threshold parameter."""
        assert "mood_threshold" not in queries.similar_tracks(7)._bindparams
        stmt = queries.similar_tracks(7, mood_column="energy", mood_threshold=0.7)
        assert stmt._bindparams["mood_threshold"].value == 0.7
        assert "AND tf.energy >= :mood_threshold" in str(stmt)

    def test_an_unknown_mood_column_is_refused(self) -> None:
        with pytest.raises(ValueError, match="unknown mood column"):
            queries.similar_tracks(7, mood_column="loudness", mood_threshold=0.5)
        with pytest.raises(ValueError, match="needs a threshold"):
            queries.similar_tracks(7, mood_column="energy")

    def test_the_candidate_scan_is_banded_on_both_cosines(self) -> None:
        """The list is ranked, never sliced: the band is the only cut."""
        low, high = queries.SIMILAR_COSINE_BAND
        sql = re.sub(r"\s+", " ", str(queries.similar_tracks(7)))
        assert f"feature_similarity BETWEEN {low} AND {high}" in sql

    def test_the_limit_builders_bind_their_limit(self) -> None:
        stmt = queries.most_played_seed_tracks(limit=25)
        assert stmt._bindparams["limit"].value == 25
        assert "LIMIT :limit" in str(stmt)

    @given(track_id=integers(min_value=1, max_value=2**31 - 1))
    @settings(max_examples=50)
    def test_every_builder_is_pure_for_any_seed(self, track_id: int) -> None:
        for builder in (queries.similar_seed, queries.similar_tracks):
            first = str(builder(track_id))
            assert str(builder(track_id)) == first, builder.__name__
        for builder in (queries.most_played_seed_tracks, queries.vibe_vector_coverage):
            first = str(builder())
            assert str(builder()) == first, builder.__name__


class TestGenreExploreBuilders:
    """E-4's builders: the genre list, one genre's affinity, its pool, KI-011.

    The behaviour lives in ``tests/test_genre_explore.py``; what this class adds
    is the *property* half every builder here must carry — a ``TextClause``, a
    bound parameter rather than an interpolated one, and purity under repetition
    — so the ratchet below can find each builder by name.
    """

    def test_every_builder_returns_a_textclause(self) -> None:
        for stmt in (
            queries.genre_play_counts(),
            queries.genre_affinity_artists("hip hop"),
            queries.genre_playlist_candidates("hip hop"),
            queries.genreless_played_artists(),
        ):
            _assert_textclause(stmt, "SELECT")

    def test_the_tag_is_always_a_bound_parameter(self) -> None:
        stmt = queries.genre_affinity_artists("hip hop")
        assert ":genre" in str(stmt)
        assert stmt._bindparams["genre"].value == "hip hop"
        pool = queries.genre_playlist_candidates("hip hop")
        assert pool._bindparams["genre"].value == "hip hop"
        assert pool._bindparams["artist_limit"].value == queries.GENRE_ARTIST_LIMIT
        assert (
            pool._bindparams["tracks_per_artist"].value
            == queries.GENRE_TRACKS_PER_ARTIST
        )

    def test_a_tag_that_carries_sql_cannot_reach_the_sql(self) -> None:
        hostile = "x'; DROP TABLE artists; --"
        for builder in (
            queries.genre_affinity_artists,
            queries.genre_playlist_candidates,
        ):
            assert "DROP TABLE" not in str(builder(hostile))

    def test_the_limits_are_clamped_and_bound(self) -> None:
        assert (
            queries.genre_play_counts(999)._bindparams["limit"].value
            == queries.GENRE_LIST_LIMIT
        )
        assert queries.genreless_played_artists(0)._bindparams["min_plays"].value == 1

    @given(
        genre=text(max_size=24),
        limit=integers(min_value=-5, max_value=500),
    )
    @settings(max_examples=50)
    def test_every_builder_is_pure_for_any_tag(self, genre: str, limit: int) -> None:
        first = str(queries.genre_affinity_artists(genre, limit))
        assert str(queries.genre_affinity_artists(genre, limit)) == first
        first = str(queries.genre_play_counts(limit))
        assert str(queries.genre_play_counts(limit)) == first
        first = str(queries.genreless_played_artists(limit))
        assert str(queries.genreless_played_artists(limit)) == first


class TestUnknownBuilders:
    """E-5's builders: the taste centroid, the artist header, the picker, the list.

    The behaviour lives in ``tests/test_unknown_tracks.py``; what this class adds
    is the *property* half every builder here must carry — a ``TextClause``, a
    bound parameter rather than an interpolated one, and purity under repetition
    — so the ratchet below can find each builder by name.
    """

    def test_every_builder_returns_a_textclause(self) -> None:
        for stmt in (
            queries.taste_centroid(),
            queries.unknown_artist_header(7),
            queries.unknown_artists(),
            queries.unknown_artist_tracks(7),
        ):
            _assert_textclause(stmt, "SELECT")

    def test_the_artist_is_always_a_bound_parameter(self) -> None:
        stmt = queries.unknown_artist_tracks(7)
        assert ":artist_id" in str(stmt)
        assert stmt._bindparams["artist_id"].value == 7
        header = queries.unknown_artist_header(7)
        assert header._bindparams["artist_id"].value == 7

    def test_an_artist_id_that_carries_sql_cannot_reach_the_sql(self) -> None:
        """The id is cast with ``int()``, so a hostile string never becomes SQL."""
        hostile = "x'; DROP TABLE artists; --"
        for builder in (queries.unknown_artist_tracks, queries.unknown_artist_header):
            with pytest.raises(ValueError):
                builder(hostile)

    def test_the_limits_are_clamped_and_bound(self) -> None:
        assert (
            queries.unknown_artist_tracks(7, limit=999)._bindparams["limit"].value
            == queries.UNKNOWN_LIMIT_MAX
        )
        assert (
            queries.unknown_artists(limit=999)._bindparams["limit"].value
            == queries.UNKNOWN_ARTIST_LIMIT_MAX
        )

    def test_the_search_pattern_is_escaped_not_interpolated(self) -> None:
        stmt = queries.unknown_artists(query="100%_raw")
        assert "100%" not in str(stmt)
        assert stmt._bindparams["pattern"].value == "%100\\%\\_raw%"

    @given(
        artist_id=integers(min_value=1, max_value=10_000),
        limit=integers(min_value=-5, max_value=500),
    )
    @settings(max_examples=50)
    def test_every_builder_is_pure_for_any_artist(
        self, artist_id: int, limit: int
    ) -> None:
        first = str(queries.unknown_artist_tracks(artist_id, limit))
        assert str(queries.unknown_artist_tracks(artist_id, limit)) == first
        first = str(queries.unknown_artist_header(artist_id))
        assert str(queries.unknown_artist_header(artist_id)) == first
        first = str(queries.unknown_artists(limit=limit))
        assert str(queries.unknown_artists(limit=limit)) == first

    @given(term=text(max_size=24))
    @settings(max_examples=50)
    def test_the_picker_search_is_pure_for_any_term(self, term: str) -> None:
        first = str(queries.unknown_artists(query=term))
        assert str(queries.unknown_artists(query=term)) == first


class TestPlaylistStudioBuilders:
    """D-5's builders: one playlist's header and its membership rows.

    The behaviour lives in ``tests/test_playlist_studio.py``; what this class adds
    is the *property* half every builder here must carry — a ``TextClause``, a
    bound parameter rather than an interpolated one, and purity under repetition —
    so the ratchet below can find each builder by name.
    """

    def test_every_builder_returns_a_textclause(self) -> None:
        for stmt in (
            playlist_edit_source(1),
            playlist_edit_rows(1, limit=100),
        ):
            _assert_textclause(stmt, "SELECT")

    def test_the_playlist_id_and_the_limit_are_bound_not_interpolated(self) -> None:
        header = playlist_edit_source(2918)
        assert ":playlist_id" in str(header)
        assert header._bindparams["playlist_id"].value == 2918
        assert "WHERE p.id = :playlist_id" in str(header)

        rows = playlist_edit_rows(2918, limit=50)
        assert rows._bindparams["playlist_id"].value == 2918
        assert rows._bindparams["limit"].value == 50
        assert "WHERE pt.playlist_id = :playlist_id" in str(rows)
        assert "LIMIT :limit" in str(rows)

    def test_the_header_counts_membership_rows_and_says_when_there_is_none(
        self,
    ) -> None:
        """The count is over ``playlist_tracks`` — the rows an edit operates on —
        and a playlist that is not there returns no rows at all, which is how a
        caller tells "missing" from "empty"."""
        sql = re.sub(r"\s+", " ", str(playlist_edit_source(1)))
        assert "FROM user_playlists p" in sql
        assert "FROM playlist_tracks pt" in sql
        assert "count(*)" in sql

    def test_the_row_read_is_a_left_join_that_orders_totally(self) -> None:
        """An editing block may not silently shorten the list it was handed, and
        it may not render the same list in two orders: the joins are LEFT (with a
        stated placeholder for a name the catalogue could not resolve) and the
        order ends in the membership id."""
        sql = re.sub(r"\s+", " ", str(playlist_edit_rows(1, limit=10)))
        assert sql.count("LEFT JOIN") == 3
        assert "COALESCE(t.name, '(unknown)')" in sql
        assert "COALESCE(a.name, '(unknown)')" in sql
        assert "ORDER BY pt.position ASC, pt.id ASC" in sql

    def test_the_release_date_is_a_typed_null_while_the_column_is_absent(self) -> None:
        """The same missing column D-4 gates on, named only when the measurement
        says it exists — and ``CAST(NULL AS date)`` keeps the row's shape stable
        so the planner is handed ``release_date=None`` rather than a key that
        appears and disappears with the flag."""
        sql = re.sub(r"\s+", " ", str(playlist_edit_rows(1, limit=10)))
        if queries.RELEASE_DATE_COLUMN_AVAILABLE:
            assert "t.release_date AS release_date" in sql
        else:
            assert "CAST(NULL AS date) AS release_date" in sql

    @given(playlist_id=integers(min_value=1, max_value=2**31 - 1), limit=small_ints)
    @settings(max_examples=50)
    def test_every_builder_is_pure_for_any_input(
        self, playlist_id: int, limit: int
    ) -> None:
        for builder, args in (
            (playlist_edit_source, (playlist_id,)),
            (playlist_edit_rows, (playlist_id, limit)),
        ):
            first = str(builder(*args))
            assert str(builder(*args)) == first, builder.__name__


class TestNewReleasesBuilders:
    """E-6's builders: the scored list and the ingest's own row.

    The behaviour lives in ``tests/test_releases.py``; what this class adds is the
    *property* half every builder here must carry — a ``TextClause``, a bound
    parameter rather than an interpolated one, and purity under repetition — so
    the ratchet below can find each builder by name.
    """

    def test_every_builder_returns_a_textclause(self) -> None:
        for stmt in (
            queries.new_releases_for_followed_artists(RELEASES_SOURCE),
            queries.new_releases_state(RELEASES_SOURCE),
        ):
            _assert_textclause(stmt, "SELECT")

    def test_the_source_is_bound_and_never_interpolated(self) -> None:
        for stmt in (
            queries.new_releases_for_followed_artists(RELEASES_SOURCE),
            queries.new_releases_state(RELEASES_SOURCE),
        ):
            assert ":source" in str(stmt)
            assert stmt._bindparams["source"].value == RELEASES_SOURCE

    def test_the_window_and_the_limit_are_bound_and_clamped(self) -> None:
        stmt = queries.new_releases_for_followed_artists(
            RELEASES_SOURCE, limit=10**6, window_days=10**6
        )
        assert stmt._bindparams["limit"].value == queries.NEW_RELEASES_LIMIT_MAX
        assert (
            stmt._bindparams["window_days"].value
            == queries.NEW_RELEASES_WINDOW_MAX_DAYS
        )
        assert (
            queries.new_releases_for_followed_artists(
                RELEASES_SOURCE, limit=-5, window_days=-5
            )
            ._bindparams["limit"]
            .value
            == 1
        )

    @given(source=text(alphabet="abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=24))
    @settings(max_examples=25)
    def test_every_builder_is_pure_for_any_source(self, source: str) -> None:
        for builder in (
            queries.new_releases_for_followed_artists,
            queries.new_releases_state,
        ):
            first = str(builder(source))
            assert str(builder(source)) == first, builder.__name__


class TestPlaylistSyncRows:
    """D-7's read: one playlist's rows with the state a bulk sync plans against.

    The behaviour lives in ``tests/test_bulk_sync.py``; what this class adds is
    the *property* half — a ``TextClause``, bound parameters, LEFT joins that
    cannot shorten the playlist, a total order, and purity under repetition — so
    the ratchet below can find the builder by name.
    """

    def test_every_builder_returns_a_textclause(self) -> None:
        assert isinstance(queries.playlist_sync_rows(7, limit=10), TextClause)

    def test_the_playlist_and_limit_are_bound_parameters(self) -> None:
        stmt = queries.playlist_sync_rows(2918, limit=500)
        assert stmt._bindparams["playlist_id"].value == 2918
        assert stmt._bindparams["limit"].value == 500
        assert "WHERE pt.playlist_id = :playlist_id" in str(stmt)
        assert "LIMIT :limit" in str(stmt)

    def test_the_read_carries_the_identity_and_the_state_a_write_needs(self) -> None:
        sql = re.sub(r"\s+", " ", str(queries.playlist_sync_rows(1, limit=10)))
        for column in (
            "t.spotify_uri AS track_uri",
            "a.spotify_uri AS artist_uri",
            "a.spotify_id AS artist_spotify_id",
            "p.spotify_id AS playlist_spotify_id",
            "(st.track_id IS NOT NULL) AS liked",
            "(fa.artist_id IS NOT NULL) AS followed",
        ):
            assert column in sql, column

    def test_the_joins_are_left_so_no_membership_row_is_dropped(self) -> None:
        """An unresolved track, artist or flag must come through as a row."""
        sql = re.sub(r"\s+", " ", str(queries.playlist_sync_rows(1, limit=10)))
        assert sql.count("LEFT JOIN") == 4
        assert "COALESCE(t.name, '(unknown)')" in sql
        assert "COALESCE(a.name, '(unknown)')" in sql

    def test_the_row_read_orders_totally(self) -> None:
        sql = re.sub(r"\s+", " ", str(queries.playlist_sync_rows(1, limit=10)))
        assert "ORDER BY pt.position ASC, pt.id ASC" in sql

    @given(playlist_id=integers(min_value=1, max_value=2**31 - 1), limit=small_ints)
    @settings(max_examples=50)
    def test_every_builder_is_pure_for_any_input(
        self, playlist_id: int, limit: int
    ) -> None:
        first = str(queries.playlist_sync_rows(playlist_id, limit))
        assert str(queries.playlist_sync_rows(playlist_id, limit)) == first


class TestPlaylistTransferBuilders:
    """D-8's one builder: a playlist's rows, with what a copy or a file carries."""

    def test_every_builder_returns_a_textclause(self) -> None:
        assert isinstance(playlist_export_rows(1, 10), TextClause)

    def test_the_rows_keep_the_playlist_s_own_order_and_its_missing_tracks(
        self,
    ) -> None:
        """The LEFT joins are the point: a membership whose track is gone is a row."""
        sql = re.sub(r"\s+", " ", str(playlist_export_rows(1, limit=10)))
        assert sql.count("LEFT JOIN") == 2
        assert "COALESCE(t.name, '(unknown)')" in sql
        assert "COALESCE(a.name, '(unknown)')" in sql
        assert "ORDER BY pt.position ASC, pt.id ASC" in sql

    def test_the_spotify_uri_is_selected_because_a_transfer_needs_it(self) -> None:
        sql = re.sub(r"\s+", " ", str(playlist_export_rows(1, limit=10)))
        assert "t.spotify_uri AS spotify_uri" in sql

    def test_the_playlist_and_the_limit_are_bound_parameters(self) -> None:
        stmt = playlist_export_rows(12, limit=34)
        assert stmt._bindparams["playlist_id"].value == 12
        assert stmt._bindparams["limit"].value == 34

    @given(playlist_id=integers(min_value=1, max_value=2**31 - 1), limit=small_ints)
    @settings(max_examples=50)
    def test_every_builder_is_pure_for_any_input(
        self, playlist_id: int, limit: int
    ) -> None:
        first = str(playlist_export_rows(playlist_id, limit))
        assert str(playlist_export_rows(playlist_id, limit)) == first


class TestCreateSimilarBuilders:
    """D-3's two builders: the source's own tracks and the ranked candidates.

    The behaviour lives in ``tests/test_create_similar.py``; what this class adds
    is the *property* half every builder here must carry — a ``TextClause``, a
    bound parameter rather than an interpolated one, and purity under repetition —
    so the ratchet below can find each builder by name.
    """

    def test_every_builder_returns_a_textclause(self) -> None:
        assert isinstance(create_similar_source_tracks([1, 2]), TextClause)
        assert isinstance(create_similar_candidates("[0.1,0.2]"), TextClause)

    def test_the_source_ids_are_bound_and_the_joins_are_left(self) -> None:
        """A source track with no features is still a source row."""
        stmt = create_similar_source_tracks([7, 8, 9])
        assert stmt._bindparams["track_ids"].value == [7, 8, 9]
        sql = re.sub(r"\s+", " ", str(stmt))
        assert "WHERE t.id = ANY(:track_ids)" in sql
        assert sql.count("LEFT JOIN") == 3
        assert "tf.feature_vector_norm::text" in sql

    def test_the_candidates_bind_every_input_they_are_given(self) -> None:
        stmt = create_similar_candidates(
            "[0.1,0.2]", vibe_vector="[0.3,0.4]", exclude_ids=[5], limit=10
        )
        assert stmt._bindparams["feature_vector"].value == "[0.1,0.2]"
        assert stmt._bindparams["vibe_vector"].value == "[0.3,0.4]"
        assert stmt._bindparams["exclude_ids"].value == [5]
        assert stmt._bindparams["limit"].value == 10

    def test_a_mood_column_outside_the_known_set_is_refused(self) -> None:
        """The column is interpolated, so the set has to be closed."""
        try:
            create_similar_candidates(
                "[0.1,0.2]",
                mood_column="energy); DROP TABLE tracks; --",
                mood_threshold=0.5,
            )
        except ValueError:
            return
        raise AssertionError("an unknown mood column was accepted")

    @given(track_ids=lists(integers(min_value=1, max_value=2**31 - 1), max_size=5))
    @settings(max_examples=50)
    def test_every_builder_is_pure_for_any_input(self, track_ids: list[int]) -> None:
        first = str(create_similar_source_tracks(track_ids))
        assert str(create_similar_source_tracks(track_ids)) == first
        second = str(create_similar_candidates("[0.1,0.2]", exclude_ids=track_ids))
        assert (
            str(create_similar_candidates("[0.1,0.2]", exclude_ids=track_ids)) == second
        )


class TestMoodDjBuilders:
    """E-7's two builders: the session's pool and the skipped artists' read.

    The behaviour lives in ``tests/test_mood_dj.py``; this class carries the
    *property* half every builder here must have — a ``TextClause``, bound
    parameters rather than interpolated ones, and purity under repetition — so
    the ratchet below can find each builder by name.
    """

    def test_every_builder_returns_a_textclause(self) -> None:
        for stmt in (
            queries.mood_dj_pool(7),
            queries.mood_dj_skipped_artists([1, 2]),
        ):
            _assert_textclause(stmt, "SELECT")

    def test_the_seed_and_the_limit_are_always_bound(self) -> None:
        stmt = queries.mood_dj_pool(7, limit=4)
        assert stmt._bindparams["seed_track_id"].value == 7
        assert stmt._bindparams["limit"].value == 4

    def test_a_mood_is_a_predicate_before_the_ranking(self) -> None:
        assert "mood_threshold" not in queries.mood_dj_pool(7)._bindparams
        stmt = queries.mood_dj_pool(7, mood_column="energy", mood_threshold=0.7)
        assert stmt._bindparams["mood_threshold"].value == 0.7
        assert "AND tf.energy >= :mood_threshold" in str(stmt)

    def test_an_unknown_mood_column_is_refused(self) -> None:
        with pytest.raises(ValueError, match="unknown mood column"):
            queries.mood_dj_pool(7, mood_column="loudness", mood_threshold=0.5)
        with pytest.raises(ValueError, match="needs a threshold"):
            queries.mood_dj_pool(7, mood_column="energy")

    def test_the_pool_is_ranked_by_e2s_own_expression(self) -> None:
        sql = re.sub(r"\s+", " ", str(queries.mood_dj_pool(7)))
        assert "COALESCE(vibe_similarity, 0)" in sql
        assert "ORDER BY score DESC, track_id ASC" in sql

    def test_the_skipped_artists_read_binds_every_id(self) -> None:
        stmt = queries.mood_dj_skipped_artists([1, 2, 3])
        assert stmt._bindparams["track_ids"].value == [1, 2, 3]
        assert "ANY(:track_ids)" in str(stmt)

    @given(track_id=integers(min_value=1, max_value=2**31 - 1))
    @settings(max_examples=50)
    def test_every_builder_is_pure_for_any_seed(self, track_id: int) -> None:
        first = str(queries.mood_dj_pool(track_id))
        assert str(queries.mood_dj_pool(track_id)) == first

    @given(track_ids=lists(integers(min_value=1, max_value=2**31 - 1), max_size=5))
    @settings(max_examples=50)
    def test_the_skipped_read_is_pure_for_any_ids(self, track_ids: list[int]) -> None:
        first = str(queries.mood_dj_skipped_artists(track_ids))
        assert str(queries.mood_dj_skipped_artists(track_ids)) == first


class TestSetlistCatalogueCandidates:
    """G-3's one statement per paste: three bound lists, equality and prefix only.

    The statement returns the *superset* of rows a paste could match and decides
    nothing itself — the matching rule lives in ``services.setlist_creator``.  What
    is property-tested here is exactly what would be silently wrong if it drifted:
    the three lists are bound by name, nothing fuzzier than ``LIKE 'prefix%'`` is
    ever emitted, and a pasted ``_``/``%``/``\\`` means the character.
    """

    def test_it_builds_a_textclause(self) -> None:
        stmt = queries.setlist_catalogue_candidates(["a"], ["b"], ["c"])
        assert isinstance(stmt, TextClause)

    def test_the_three_lists_are_bound_by_name(self) -> None:
        stmt = queries.setlist_catalogue_candidates(
            artist_keys=["the beatles"],
            title_keys=["hey jude"],
            title_prefixes=["hey jude"],
        )
        assert stmt._bindparams["artist_keys"].value == ["the beatles"]
        assert stmt._bindparams["title_keys"].value == ["hey jude"]
        assert stmt._bindparams["title_prefixes"].value == ["hey jude%"]

    def test_the_match_is_equality_or_prefix_and_never_similarity(self) -> None:
        sql = re.sub(r"\s+", " ", str(queries.setlist_catalogue_candidates([], [], [])))
        assert "lower(btrim(a.name)) = ANY(:artist_keys)" in sql
        assert "lower(btrim(t.name)) = ANY(:title_keys)" in sql
        assert "lower(btrim(t.name)) LIKE ANY(:title_prefixes)" in sql
        # The wildcard lives in the *bound value*, never in the SQL: a literal %
        # in the statement would be a wildcard nothing escapes.
        assert "%" not in sql

    def test_it_reads_the_catalogue_and_orders_deterministically(self) -> None:
        sql = re.sub(
            r"\s+", " ", str(queries.setlist_catalogue_candidates(["a"], ["b"], ["c"]))
        )
        assert "FROM tracks AS t" in sql
        assert "JOIN artists AS a ON a.id = t.artist_id" in sql
        assert "ORDER BY t.id ASC" in sql

    def test_a_pasted_wildcard_means_the_character(self) -> None:
        stmt = queries.setlist_catalogue_candidates([], [], ["a_b", "50%", "x\\y"])
        assert stmt._bindparams["title_prefixes"].value == [
            "a\\_b%",
            "50\\%%",
            "x\\\\y%",
        ]

    def test_an_empty_list_is_a_legitimate_argument(self) -> None:
        stmt = queries.setlist_catalogue_candidates([], [], [])
        assert stmt._bindparams["artist_keys"].value == []
        assert stmt._bindparams["title_keys"].value == []
        assert stmt._bindparams["title_prefixes"].value == []

    def test_an_empty_prefix_is_dropped_rather_than_matching_the_catalogue(
        self,
    ) -> None:
        stmt = queries.setlist_catalogue_candidates([], [], ["", "abc"])
        assert stmt._bindparams["title_prefixes"].value == ["abc%"]

    @given(
        artist_keys=lists(text(min_size=1, max_size=20), max_size=8),
        title_keys=lists(text(min_size=1, max_size=60), max_size=8),
        title_prefixes=lists(text(min_size=1, max_size=60), max_size=8),
    )
    @settings(max_examples=50)
    def test_it_is_pure_for_any_paste(
        self,
        artist_keys: list[str],
        title_keys: list[str],
        title_prefixes: list[str],
    ) -> None:
        first = str(
            queries.setlist_catalogue_candidates(
                artist_keys, title_keys, title_prefixes
            )
        )
        assert (
            str(
                queries.setlist_catalogue_candidates(
                    artist_keys, title_keys, title_prefixes
                )
            )
            == first
        )


class TestEveryBuilderIsPropertyTested:
    """The ratchet: a query builder without property tests fails here."""

    def test_the_introspection_is_not_vacuous(self) -> None:
        assert _MUST_BE_FOUND <= _builders()

    def test_no_builder_ships_without_a_property_test(self) -> None:
        missing = sorted(_builders() - _builders_this_module_calls())
        assert missing == [], (
            "these query builders have no property test in this module: "
            + ", ".join(missing)
        )

    def test_the_builders_requiring_arguments_are_real_builders(self) -> None:
        assert BUILDERS_REQUIRING_ARGUMENTS <= _builders()

    def test_every_builder_is_pure(self) -> None:
        """Two calls with the same arguments produce the same SQL."""
        for name in sorted(_builders()):
            if name in BUILDERS_REQUIRING_ARGUMENTS:
                continue
            builder = getattr(queries, name)
            first = builder()
            assert isinstance(first, TextClause), f"{name} did not build a TextClause"
            assert str(builder()) == str(first), f"{name} is not pure"
