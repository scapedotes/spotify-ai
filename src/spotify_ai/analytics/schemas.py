"""Pydantic response schemas for the Spotify Analytics API.

Every model uses ``model_config`` with ``from_attributes=True`` so that ORM
rows or raw dicts can be fed in directly when convenient.
"""

import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# Top artists
# ---------------------------------------------------------------------------


class TopArtistResponse(BaseModel):
    """A single artist entry in the top-artists leaderboard."""

    model_config = ConfigDict(from_attributes=True)

    name: str = Field(description="Artist or creator name")
    plays: int = Field(ge=0, description="Total play count in the period")
    hours: float = Field(ge=0, description="Total hours listened")
    genre_hint: str | None = Field(
        default=None, description="Comma-separated genre tags (first artist genre)"
    )


# ---------------------------------------------------------------------------
# Top tracks
# ---------------------------------------------------------------------------


class TopTrackResponse(BaseModel):
    """A single track entry in the top-tracks leaderboard.

    ``spotify_id``/``spotify_uri`` are what the dual-action row needs to link
    the official ``open.spotify.com/track/<id>`` URL instead of Spotify's search
    page (KI-027).  Both are optional and default to ``None``: imported history
    can identify a track only by a synthetic local URI, and a row with no real
    id must keep the documented search fallback rather than point at a page
    Spotify will 404.
    """

    model_config = ConfigDict(from_attributes=True)

    name: str = Field(description="Track name")
    artist_name: str = Field(description="Primary artist name")
    plays: int = Field(ge=0, description="Total play count in the period")
    hours: float = Field(ge=0, description="Total hours listened")
    spotify_id: str | None = Field(
        default=None,
        description="Real Spotify track ID — the deep link's path segment",
    )
    spotify_uri: str | None = Field(
        default=None,
        description="Stored Spotify track URI (may be a synthetic local id)",
    )


# ---------------------------------------------------------------------------
# Listening stats
# ---------------------------------------------------------------------------


class PeriodRange(BaseModel):
    """Inclusive date range for a listening-stats query."""

    from_date: datetime.date = Field(description="Start date (inclusive)")
    to_date: datetime.date = Field(description="End date (inclusive)")


class ListeningStats(BaseModel):
    """Aggregated listening statistics for a date range."""

    model_config = ConfigDict(from_attributes=True)

    total_plays: int = Field(ge=0, description="Total plays in the period")
    total_hours: float = Field(ge=0, description="Total hours listened")
    unique_artists: int = Field(ge=0, description="Distinct artists played")
    unique_tracks: int = Field(ge=0, description="Distinct tracks played")
    period: PeriodRange = Field(description="The queried date range")


# ---------------------------------------------------------------------------
# Genre distribution
# ---------------------------------------------------------------------------


class GenreDistribution(BaseModel):
    """A single genre with its play count and share."""

    model_config = ConfigDict(from_attributes=True)

    genre: str = Field(description="Genre tag (lowercased, trimmed)")
    plays: int = Field(ge=0, description="Play count attributed to this genre")
    percentage: float = Field(
        ge=0, le=100, description="Percentage of total plays in the period"
    )


# ---------------------------------------------------------------------------
# Hourly patterns
# ---------------------------------------------------------------------------


class HourlyPattern(BaseModel):
    """Listening volume statistics for a single hour of the day."""

    model_config = ConfigDict(from_attributes=True)

    hour: int = Field(ge=0, le=23, description="Hour of day (0-23)")
    plays: int = Field(ge=0, description="Total plays at this hour")
    avg_duration_seconds: float | None = Field(
        default=None, ge=0, description="Average play duration in seconds"
    )


class ListeningClock(BaseModel):
    """C-7 · Listening clock: hour-of-day histogram with computed peak and timezone."""

    model_config = ConfigDict(from_attributes=True)

    hours: list[HourlyPattern] = Field(
        description="24 hour slots (0-23) with play counts and duration"
    )
    peak_hour: int = Field(ge=0, le=23, description="Hour with the most plays (0-23)")
    peak_plays: int = Field(ge=0, description="Play count at the peak hour")
    headline_sentence: str = Field(
        description="Formatted sentence, e.g. 'You press play most at 17:00'"
    )
    timezone: str = Field(
        default="UTC", description="Timezone name for display and calculation"
    )


# ---------------------------------------------------------------------------
# Daily trend
# ---------------------------------------------------------------------------


class DailyTrend(BaseModel):
    """A single day in the daily listening trend."""

    model_config = ConfigDict(from_attributes=True)

    date: datetime.date = Field(description="Calendar date")
    plays: int = Field(ge=0, description="Total plays on this date")
    hours: float = Field(ge=0, description="Total hours listened")
    skip_rate: float | None = Field(
        default=None, ge=0, le=1, description="Fraction of plays that were skipped"
    )


# ---------------------------------------------------------------------------
# Platform usage
# ---------------------------------------------------------------------------


class PlatformUsageItem(BaseModel):
    """Aggregated usage metrics for a single platform."""

    model_config = ConfigDict(from_attributes=True)

    platform: str = Field(description="Platform name (e.g. spotify, apple_music)")
    plays: int = Field(ge=0, description="Total plays on this platform")
    hours: float = Field(ge=0, description="Total hours listened")


# ---------------------------------------------------------------------------
# Total stats
# ---------------------------------------------------------------------------


class TotalStats(BaseModel):
    """Lifetime aggregate statistics across all listening history."""

    model_config = ConfigDict(from_attributes=True)

    total_plays: int = Field(ge=0, description="Total plays all time")
    total_hours: float = Field(ge=0, description="Total hours listened all time")
    timespan_years: float = Field(
        ge=0, description="Date-range span of listening history in years"
    )
    unique_artists: int = Field(ge=0, description="Distinct artists ever played")
    unique_tracks: int = Field(ge=0, description="Distinct tracks ever played")
    avg_daily_plays: float = Field(
        ge=0, description="Average plays per day across history"
    )


# ---------------------------------------------------------------------------
# Dashboard summary
# ---------------------------------------------------------------------------


class MonthlyTrend(BaseModel):
    """A single month in the monthly listening trend."""

    model_config = ConfigDict(from_attributes=True)

    year_month: str = Field(description="YYYY-MM label for the month")
    month_start: datetime.date = Field(description="First day of the month")
    plays: int = Field(ge=0, description="Total plays in this month")
    hours: float = Field(ge=0, description="Total hours listened in this month")


class DayOfWeekBreakdown(BaseModel):
    """Listening statistics aggregated by day of the week."""

    model_config = ConfigDict(from_attributes=True)

    day_num: int = Field(ge=0, le=6, description="Day of week number (0=Sun, 6=Sat)")
    day_name: str = Field(description="Full day name (trimmed)")
    plays: int = Field(ge=0, description="Total plays on this day")
    hours: float = Field(ge=0, description="Total hours on this day")
    skip_rate: float | None = Field(
        default=None, ge=0, le=1, description="Skip rate on this day"
    )


class InsightsSummary(BaseModel):
    """Combined payload for the insights page."""

    total_stats: TotalStats = Field(description="Lifetime aggregate statistics")
    monthly_trend: list[MonthlyTrend] = Field(
        description="Monthly plays over all history"
    )
    day_of_week: list[DayOfWeekBreakdown] = Field(
        description="Listening by day of week"
    )
    platform_breakdown: list[PlatformUsageItem] = Field(
        description="Aggregate usage by platform"
    )
    overall_skip_rate: float | None = Field(
        default=None, description="Global skip rate"
    )
    top_artists_all_time: list[TopArtistResponse] = Field(
        description="Top 20 artists all time"
    )
    top_tracks_all_time: list[TopTrackResponse] = Field(
        description="Top 20 tracks all time"
    )


class ListeningStreak(BaseModel):
    """Current and all-time listening streak data."""

    model_config = ConfigDict(from_attributes=True)

    current_streak_days: int = Field(
        ge=0, description="Current consecutive listening days"
    )
    longest_streak_days: int = Field(
        ge=0, description="Longest consecutive listening days ever"
    )
    streak_start: datetime.date | None = Field(
        default=None, description="Start date of current streak"
    )
    streak_end: datetime.date | None = Field(
        default=None, description="End date of current streak"
    )


class DashboardSummary(BaseModel):
    """Combined payload returned by the ``/api/summary`` endpoint."""

    top_artists: list[TopArtistResponse] = Field(
        description="Top 10 artists over the trailing 30 days"
    )
    top_tracks: list[TopTrackResponse] = Field(
        description="Top 10 tracks over the trailing 30 days"
    )
    total_stats: TotalStats = Field(description="Lifetime aggregate statistics")
    hourly_patterns: list[HourlyPattern] = Field(
        description="Listening volume by hour of day"
    )
    platform_breakdown: list[PlatformUsageItem] = Field(
        description="Aggregate usage by platform"
    )
    recent_trend: list[DailyTrend] = Field(
        description="Daily listening trend over the trailing 30 days"
    )


class StatsHome(BaseModel):
    """C-2 · the period-aware stats home in one payload.

    Three collapsible leaderboards — top artists, top songs, top genres — all
    counted over **one** window, and every row carries that window (``period_days``)
    because the query that produced it named it in its own SQL.  ``period_label``
    is the human name for the window, taken from the period table rather than
    re-derived here, so the heading and the numbers can never disagree.
    """

    period_days: int = Field(
        ge=1, description="The trailing window, in days, every list was counted over"
    )
    period_label: str = Field(
        description="Human label for the window (from the period table)"
    )
    top_artists: list[TopArtistResponse] = Field(
        description="Most-played artists within the window"
    )
    top_tracks: list[TopTrackResponse] = Field(
        description="Most-played songs within the window"
    )
    top_genres: list[GenreDistribution] = Field(
        description="Most-played genres within the window"
    )


# ---------------------------------------------------------------------------
# Mood map (C-3)
# ---------------------------------------------------------------------------


class MoodPoint(BaseModel):
    """One feature-bearing track of the period, as plotted on the mood map.

    ``energy``/``valence`` are the point's coordinates; ``quadrant`` is the
    named quadrant the SQL put it in.  A point always has both coordinates and
    therefore always has a quadrant — a track the map cannot place (no feature
    row) simply has no point, and is reported as an excluded figure instead.
    """

    model_config = ConfigDict(from_attributes=True)

    track_id: int = Field(description="Track database ID")
    name: str = Field(description="Track name")
    artist_name: str = Field(description="Primary artist name")
    energy: float = Field(ge=0, le=1, description="Energy axis (0-1)")
    valence: float = Field(ge=0, le=1, description="Valence axis (0-1)")
    plays: int = Field(ge=0, description="Plays of this track within the period")
    quadrant: str = Field(description="Named quadrant: Happy | Angry | Sad | Chill")


class MoodQuadrant(BaseModel):
    """A named quadrant and the number of plotted tracks that fall in it."""

    model_config = ConfigDict(from_attributes=True)

    name: str = Field(description="Quadrant name (Happy | Angry | Sad | Chill)")
    count: int = Field(ge=0, description="Feature-bearing tracks in this quadrant")
    share: float = Field(
        ge=0, le=1, description="count / mapped_tracks (0 when nothing is mapped)"
    )


class MoodMap(BaseModel):
    """C-3 · every feature-bearing track of the period, energy × valence.

    One payload, one window.  ``points`` are the plotted tracks and ``quadrants``
    are the four named counts, both taken from the same SQL rows, so
    ``sum(quadrant counts) == mapped_tracks == len(points)`` holds by
    construction.  ``excluded_tracks`` is the period's played tracks the map
    cannot place (no usable features); it is shown beside the map, never folded
    into a quadrant.  ``played_tracks`` is the explicit denominator:
    ``mapped_tracks + excluded_tracks``.
    """

    period_days: int = Field(
        ge=1, description="The trailing window, in days, the map was counted over"
    )
    period_label: str = Field(
        description="Human label for the window (from the period table)"
    )
    points: list[MoodPoint] = Field(
        description="Every feature-bearing track of the period — one plotted point each"
    )
    quadrants: list[MoodQuadrant] = Field(
        description="The four named quadrant counts, SQL-computed, in display order"
    )
    mapped_tracks: int = Field(
        ge=0, description="Feature-bearing tracks in the period (== len(points))"
    )
    excluded_tracks: int = Field(
        ge=0, description="Played tracks with no usable features — excluded, not a mood"
    )
    played_tracks: int = Field(
        ge=0,
        description="Every distinct track played in the period (mapped + excluded)",
    )


# ---------------------------------------------------------------------------
# Tempo breakdown (C-8)
# ---------------------------------------------------------------------------


class TempoBucketItem(BaseModel):
    """C-8 · A single tempo bucket with track and play counts."""

    model_config = ConfigDict(from_attributes=True)

    bucket: str = Field(description="Bucket identifier: Slow, Medium, Upbeat, Fast")
    label: str = Field(description="Label with BPM range, e.g. 'Upbeat (120–150 BPM)'")
    track_count: int = Field(ge=0, description="Unique tracks in this bucket")
    play_count: int = Field(ge=0, description="Total plays attributed to this bucket")
    percentage: float = Field(ge=0, le=100, description="Percentage of mapped tracks")


class TempoBreakdown(BaseModel):
    """C-8 · Complete tempo breakdown over a window with explicit denominator."""

    model_config = ConfigDict(from_attributes=True)

    period_days: int = Field(ge=1, description="Trailing window in days")
    period_label: str = Field(description="Human label from the period table")
    buckets: list[TempoBucketItem] = Field(description="All 4 tempo buckets in order")
    mapped_tracks: int = Field(ge=0, description="Tracks with valid tempo features")
    total_plays: int = Field(ge=0, description="Plays across mapped tracks")
    played_tracks: int = Field(ge=0, description="All distinct tracks played in window")
    excluded_tracks: int = Field(ge=0, description="Tracks excluded (no/invalid tempo)")


# ---------------------------------------------------------------------------
# Search result
# ---------------------------------------------------------------------------


#: The catalogue entities the one search field covers (roadmap **E-9**).  The
#: order is also the order equal-quality matches are presented in.
SearchKind = Literal["artist", "track", "album", "playlist"]


class SearchResult(BaseModel):
    """One hit from the catalogue search — a track, artist, album or playlist.

    E-9 widened the old track-only result: ``kind`` says which catalogue the row
    came from, ``subtitle`` carries the second line where the row has one (a
    track's artist), and ``spotify_id`` is the bare Spotify id when the row's
    ``spotify_uri`` holds a real one — a ``local:`` URI (KI-027) yields ``None``
    and the surface falls back to Spotify's search URL.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="Row id in the table ``kind`` names")
    name: str = Field(description="Name of the track, artist, album or playlist")
    kind: SearchKind = Field(
        default="track", description="Which catalogue the hit came from"
    )
    artist_name: str = Field(
        default="",
        description="Primary artist name (tracks and albums; empty for artist/playlist)",
    )
    subtitle: str = Field(
        default="",
        description="Second line of the hit: the artist for a track, else empty",
    )
    spotify_id: str | None = Field(
        default=None,
        description="Bare Spotify id for the hit, or ``None`` when the row has none",
    )
    duration_ms: int | None = Field(
        default=None, ge=0, description="Track duration in milliseconds"
    )
    display: str = Field(description="Formatted display string: ``Artist -- Track``")


class HistoryExportRow(BaseModel):
    """One play, as it appears in the CSV export.

    ``listening_history`` names its timestamp column ``ts``; the export's
    contract — and its CSV header — calls it ``played_at``.
    """

    model_config = ConfigDict(from_attributes=True)

    track_name: str = Field(description="Track name")
    artist_name: str = Field(description="Primary artist name")
    platform: str = Field(description="Playback platform, or ``(unknown)``")
    played_at: datetime.datetime = Field(description="When the play happened")
