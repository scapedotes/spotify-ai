"""Property-based tests for SQL query invariants.

Uses Hypothesis to verify that every SQL query function produces valid
``TextClause`` objects with correct structure regardless of input values.
No database calls — these tests validate SQL *generation* only.
"""

from hypothesis import given, settings
from hypothesis.strategies import integers, text
from spotify_ai.db.queries import (
    get_daily_skip_rate,
    get_daily_trend,
    get_genre_distribution,
    get_top_artists,
    get_top_tracks,
    get_tracks_needing_audio_features,
    get_tracks_needing_enrichment,
    get_tracks_needing_stats,
    get_tracks_needing_vibe_vectors,
    search_tracks,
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
# Search Tracks
# ---------------------------------------------------------------------------


class TestSearchTracks:
    """Property-based invariants for ``search_tracks``."""

    @given(query=valid_text, limit=small_ints)
    @settings(max_examples=50)
    def test_returns_textclause(self, query: str, limit: int) -> None:
        stmt = search_tracks(query=query, limit=limit)
        _assert_textclause(stmt, "SELECT")
        sql = str(stmt)
        assert "LOWER" in sql
        assert "LIMIT" in sql

    @given(limit=large_ints)
    @settings(max_examples=5)
    def test_large_limit(self, limit: int) -> None:
        stmt = search_tracks(query="test", limit=limit)
        _assert_textclause(stmt, "LIMIT")

    def test_empty_query(self) -> None:
        """Empty search query still produces valid SQL with LOWER and LIMIT."""
        stmt = search_tracks(query="", limit=20)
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
