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
    """A single artist entry in the top-artists leaderboard.

    ``artist_id`` is ``artists.id`` — the row's own page (C-6).  It is optional
    only for backwards compatibility with a payload built by hand; the query
    always selects it, because without it a leaderboard row would have no
    destination.
    """

    model_config = ConfigDict(from_attributes=True)

    name: str = Field(description="Artist or creator name")
    plays: int = Field(ge=0, description="Total play count in the period")
    hours: float = Field(ge=0, description="Total hours listened")
    genre_hint: str | None = Field(
        default=None, description="Comma-separated genre tags (first artist genre)"
    )
    artist_id: int | None = Field(
        default=None, description="``artists.id`` — the row's own page (C-6)"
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

    ``track_id`` is ``tracks.id`` — our own track page (C-5).  The artist page's
    rows carry it so each one opens the same context page a history row does.
    """

    model_config = ConfigDict(from_attributes=True)

    name: str = Field(description="Track name")
    artist_name: str = Field(description="Primary artist name")
    plays: int = Field(ge=0, description="Total play count in the period")
    hours: float = Field(ge=0, description="Total hours listened")
    track_id: int | None = Field(
        default=None, description="``tracks.id`` — our own track page (C-5)"
    )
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


class PlatformDeviceItem(BaseModel):
    """One cleaned raw device row inside a platform family."""

    label: str = Field(description="Display-safe raw device label")
    plays: int = Field(ge=0, description="Total plays on this device")
    hours: float = Field(ge=0, description="Total hours on this device")


class PlatformFamilyItem(BaseModel):
    """A grouped platform family (e.g. iOS, Windows) with its raw devices."""

    model_config = ConfigDict(from_attributes=True)

    family: str = Field(description="Normalized platform family")
    plays: int = Field(ge=0, description="Total plays across the family")
    hours: float = Field(ge=0, description="Total hours across the family")
    share: float = Field(ge=0, le=100, description="Share of all plays, percent")
    devices: list[PlatformDeviceItem] = Field(
        default_factory=list, description="Raw devices rolled into this family"
    )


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


class StreakCalendarDay(BaseModel):
    """C-14 · one day's square in the year heatmap.

    ``level`` is the pre-computed heat (0 = no listening, 1-4 = quarters of the
    busiest day in the window), so the template renders a class and never
    re-derives a threshold from the numbers around it.
    """

    model_config = ConfigDict(from_attributes=True)

    day: datetime.date = Field(description="The calendar day this cell is")
    plays: int = Field(ge=0, description="Plays on this day")
    hours: float = Field(ge=0, description="Hours listened on this day")
    level: int = Field(ge=0, le=4, description="Heat level, 0-4")


class StreakCalendar(BaseModel):
    """C-14 · the year of daily listening as a heatmap, plus the streak totals.

    One cell per day in ``[window_start, window_end]`` — days with no listening
    included, as level 0 — so the gaps are visible.  ``leading_blanks`` is the
    weekday offset the grid's first column needs and ``weeks`` its column count;
    together with the ordered ``days`` they are all the layout the template
    needs.  ``headline_sentence`` states the current streak in words and carries
    the same number as ``current_streak_days`` (both come from
    :func:`spotify_ai.analytics.streak.streak_sentence`).
    """

    model_config = ConfigDict(from_attributes=True)

    window_start: datetime.date = Field(description="First day of the heatmap")
    window_end: datetime.date = Field(description="Last day of the heatmap")
    weeks: int = Field(ge=0, description="Columns in the heatmap grid")
    leading_blanks: int = Field(
        ge=0, le=6, description="Empty squares before the first day's weekday"
    )
    days: list[StreakCalendarDay] = Field(description="Every day of the window")
    listened_days: int = Field(ge=0, description="Days in the window with a play")
    current_streak_days: int = Field(ge=0, description="Length of the current run")
    longest_streak_days: int = Field(ge=0, description="Longest run in the window")
    current_streak_start: datetime.date | None = Field(
        default=None, description="First day of the current run"
    )
    current_streak_end: datetime.date | None = Field(
        default=None, description="Last day of the current run"
    )
    longest_streak_start: datetime.date | None = Field(
        default=None, description="First day of the longest run"
    )
    longest_streak_end: datetime.date | None = Field(
        default=None, description="Last day of the longest run"
    )
    headline_sentence: str = Field(
        description="The current streak in words, e.g. 'Your current listening streak is 12 days'"
    )
    timezone: str = Field(
        default="UTC", description="Timezone the local day edge was decided in"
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
# Recent-sound radar (C-9)
# ---------------------------------------------------------------------------

#: The word a reader sees for each radar axis, keyed by the ``track_features``
#: column.  The axis *set and order* live once, in
#: ``spotify_ai.db.queries.RADAR_AXES`` (the SQL averages exactly those columns);
#: this is only the display name for each of them, and
#: ``tests/test_sound_radar.py`` pins the two together so a seventh axis cannot
#: enter the query without a label, nor a label without a column behind it.
RADAR_AXIS_LABELS: dict[str, str] = {
    "danceability": "Danceability",
    "energy": "Energy",
    "speechiness": "Speechiness",
    "instrumentalness": "Instrumentalness",
    "valence": "Valence",
    "acousticness": "Acousticness",
}


class RadarAxis(BaseModel):
    """C-9 · one radar axis over the period, and over the period before it.

    ``current`` is the period's mean and is always present: an axis only appears
    in a payload when the period has tracks to average, so there is never a
    "mean of nothing" to misreport as ``0.0``.

    ``previous`` is ``None`` — **not** ``0.0`` — when there is no earlier window
    to average.  A zero would be a number the database never held and would read
    as "the previous period was silent on this axis", which is a different and
    false claim; C-9's acceptance is that the previous series is *absent*.
    """

    model_config = ConfigDict(from_attributes=True)

    axis: str = Field(description="Column name in track_features, e.g. danceability")
    label: str = Field(description="Display name for the axis")
    current: float = Field(ge=0, le=1, description="Mean over the period's tracks")
    previous: float | None = Field(
        default=None,
        ge=0,
        le=1,
        description="Mean over the previous period; None when there is no earlier data",
    )


class SoundRadar(BaseModel):
    """C-9 · the period's mean audio-feature shape, the period before it behind it.

    ``axes`` is empty when the period has no feature-bearing track at all — there
    is no mean to draw, and the surface says so rather than drawing a polygon at
    zero.  Otherwise it holds all six axes in draw order, from one query that
    returned both series (see :func:`spotify_ai.db.queries.get_sound_radar`).

    ``previous_available`` is the chart's own sentence and is derived, not
    stored: True only when a complete second series exists to ghost.
    ``current_tracks``/``previous_tracks`` are the feature-bearing track counts
    the means were taken over, and ``played_tracks``/``excluded_tracks`` the
    period's explicit denominator (the C-3 rule), so a partial series can never
    be stated as if it covered every track played.
    """

    model_config = ConfigDict(from_attributes=True)

    period_days: int = Field(ge=1, description="Trailing window in days")
    period_label: str = Field(description="Human label from the period table")
    axes: list[RadarAxis] = Field(
        description="The six axis means in draw order (empty when nothing is mapped)"
    )
    current_tracks: int = Field(
        ge=0, description="Feature-bearing tracks the current means were taken over"
    )
    current_plays: int = Field(ge=0, description="Plays of those tracks in the period")
    played_tracks: int = Field(
        ge=0, description="Every distinct track played in the period"
    )
    excluded_tracks: int = Field(
        ge=0, description="Played tracks without a usable feature row"
    )
    previous_tracks: int = Field(
        ge=0, description="Feature-bearing tracks the previous means were taken over"
    )
    previous_plays: int = Field(
        ge=0, description="Plays of those tracks in the previous window"
    )

    @property
    def previous_available(self) -> bool:
        """Whether there is a complete second series to ghost behind the first.

        True only when a polygon exists to be ghosted (``axes`` is non-empty)
        *and* the earlier window contributed one: every axis carries a mean and
        the earlier window mapped at least one track.  The partial asks this, so
        "there is no previous period" is a statement the chart makes rather than
        six zeros it draws.
        """
        return (
            bool(self.axes)
            and self.previous_tracks > 0
            and all(axis.previous is not None for axis in self.axes)
        )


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


# ---------------------------------------------------------------------------
# Playback history (C-5)
# ---------------------------------------------------------------------------


class PlaybackHistoryRow(BaseModel):
    """One play, as *Recently played* renders it (``IMG-13``).

    The row carries a track's identity (``track_id``/``name``/``artist_name``/
    ``spotify_id``/``spotify_uri``) so the shared dual-action row (B-6) can be
    rendered from it untouched — that macro reads exactly those attribute names.

    ``observed_at`` is when the play was observed — ``listening_history.ts``,
    which is the column the roadmap's acceptance criterion calls ``observed_at``.
    ``observed_at_label`` is the relative phrase (*"a day ago"*) **rendered here,
    on the server**, from ``observed_at``: it is computed in
    :func:`spotify_ai.core.relative_time.relative_time` rather than by a script,
    so it is present in the first byte of HTML and is what a test can assert.

    ``genre`` is the artist's first genre tag (or ``None`` when the artist has
    none synced); ``source``/``platform`` say where the play came from and on
    what — imported history and an API sync are different kinds of fact, and the
    row distinguishes them rather than presenting both as "a play".
    """

    model_config = ConfigDict(from_attributes=True)

    play_id: int = Field(description="``listening_history.id`` of this play")
    observed_at: datetime.datetime = Field(description="When the play was observed")
    observed_at_label: str = Field(description='Relative time, e.g. "a day ago"')
    track_id: int = Field(description="``tracks.id``, for the Open context link")
    name: str = Field(description="Track name")
    artist_name: str = Field(description="Primary artist name")
    genre: str | None = Field(default=None, description="First artist genre tag")
    source: str = Field(description="How the play reached the database")
    platform: str = Field(description="Playback platform, or ``(unknown)``")
    ms_played: int = Field(ge=0, description="Milliseconds played")
    skipped: bool | None = Field(default=None, description="Whether the play skipped")
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")


class PlaybackHistoryPage(BaseModel):
    """One page of the history, plus the cursor that continues it.

    ``next_cursor`` is present only when a full page came back, so "no cursor"
    means "this is the end" rather than "ask again and find out".  It names the
    last row *delivered*; the next request asks for plays strictly older than it,
    which is what makes paging stable while new plays arrive (C-5).
    """

    model_config = ConfigDict(from_attributes=True)

    rows: list[PlaybackHistoryRow] = Field(description="This page, newest first")
    next_cursor: str | None = Field(
        default=None, description="Opaque cursor for the next page, or None at the end"
    )
    limit: int = Field(ge=1, description="Page size that produced these rows")


# ---------------------------------------------------------------------------
# Time machine / anniversaries and the rediscovery queue (C-11)
# ---------------------------------------------------------------------------


class AnniversaryYear(BaseModel):
    """One year's *"this week in 20xx"*: the window, what it held, and a sample.

    The window is the year's own — *on/around the anchor's month and day, in
    this year* — and both ends are carried so the row can state the dates it
    counted rather than leaving the reader to work them out from the year.
    ``years_ago`` is measured from the **data** anchor (the newest play), not
    from the wall clock: this dataset stops in the past, and "13 years ago" has
    to mean thirteen years before the history ends.

    ``plays`` and ``distinct_tracks`` are the whole window; ``matches`` is the
    newest ``ANNIVERSARY_PLAYS_PER_YEAR`` of them, and the template says so when
    the two counts differ — a cap the reader can see is not a wrong number.
    """

    model_config = ConfigDict(from_attributes=True)

    year: int = Field(ge=1900, le=2100, description="The calendar year of this window")
    years_ago: int = Field(ge=0, description="Years before the data anchor")
    window_start: datetime.date = Field(description="First day counted, inclusive")
    window_end: datetime.date = Field(description="Last day counted, inclusive")
    plays: int = Field(ge=0, description="Plays in the whole window")
    hours: float = Field(ge=0, description="Hours listened in the window")
    distinct_tracks: int = Field(ge=0, description="Distinct tracks in the window")
    matches: list[PlaybackHistoryRow] = Field(
        default_factory=list, description="The window's newest plays"
    )


class RediscoveryTrack(BaseModel):
    """One neglected track: not played in ≥ ``years_since`` years (C-11).

    ``last_played_label`` is the relative phrase (*"6 years ago"*), rendered on
    the server from ``last_played_at`` through the shared
    :func:`spotify_ai.core.relative_time.relative_time` — the same function the
    history rows use, so the two surfaces cannot disagree about the age of a
    play.  ``track_id``/``name``/``artist_name``/``spotify_id``/``spotify_uri``
    are exactly the attributes the shared dual-action row (B-6) reads, so a
    queue row and a history row render through one macro.
    """

    model_config = ConfigDict(from_attributes=True)

    track_id: int = Field(description="``tracks.id``, for the Open context link")
    name: str = Field(description="Track name")
    artist_name: str = Field(description="Primary artist name")
    genre: str | None = Field(default=None, description="First artist genre tag")
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")
    last_played_at: datetime.datetime = Field(description="The track's newest play")
    last_played_label: str = Field(description='Relative time, e.g. "6 years ago"')
    years_since: int = Field(ge=0, description="Whole years since that play")
    total_plays: int = Field(ge=0, description="Plays in the whole history")


class TimeMachine(BaseModel):
    """C-11 · a dated view of the history, with a rediscovery queue.

    ``anchor`` is the day the view is centred on (the page's ``?on=``),
    ``window_days`` is how far either side counts as *on/around that date*, and
    ``window_start``/``window_end`` are the resolved bounds of the anchor's own
    year — the numbers a caller (or a test) asserts the window from, instead of
    recomputing it the way the view did.

    ``years`` is one :class:`AnniversaryYear` per year the history covers,
    newest first, so the first row is the anchor's own year and the rest read as
    the anniversaries behind it.  ``data_anchor`` is the newest play's date: it
    is what the rediscovery threshold is measured from and it is stated on the
    page, because "not played in N years" is meaningless without saying N years
    before *when*.
    """

    model_config = ConfigDict(from_attributes=True)

    anchor: datetime.date = Field(description="The day the view is centred on")
    window_days: int = Field(ge=0, description="Days either side of the anchor")
    window_start: datetime.date = Field(description="First day of the anchor window")
    window_end: datetime.date = Field(description="Last day of the anchor window")
    window_label: str = Field(description='The window in words, e.g. "25 Sep – 1 Oct"')
    years: list[AnniversaryYear] = Field(
        default_factory=list, description="One row per year, newest first"
    )
    years_with_plays: int = Field(
        ge=0, description="How many of those years had a play in their window"
    )
    data_anchor: datetime.date = Field(description="The newest play's date")
    rediscovery_years: int = Field(ge=1, description="The ≥ N years of the queue")
    rediscovery: list[RediscoveryTrack] = Field(
        default_factory=list, description="Neglected tracks, longest-abandoned first"
    )
    fell_back: bool = Field(
        default=False,
        description="The requested date was unreadable and the data anchor was used",
    )


class TrackFeatureSet(BaseModel):
    """A track's audio features — the *features* half of the context page.

    Only the columns that exist are carried, and a track with no feature row
    yields ``None`` instead of this model: a made-up ``0.5`` would be a claim
    about a track nobody measured.
    """

    model_config = ConfigDict(from_attributes=True)

    danceability: float = Field(description="0.0-1.0")
    energy: float = Field(description="0.0-1.0")
    loudness: float = Field(description="dB, typically -60 to 0")
    speechiness: float = Field(description="0.0-1.0")
    acousticness: float = Field(description="0.0-1.0")
    instrumentalness: float = Field(description="0.0-1.0")
    liveness: float = Field(description="0.0-1.0")
    valence: float = Field(description="0.0-1.0 musical positivity")
    tempo: float = Field(description="Beats per minute")
    key: str | None = Field(default=None, description="Pitch class")
    mode: str | None = Field(default=None, description="1 major, 0 minor")
    time_signature: str | None = Field(default=None, description="Beats per bar")


class TrackMemory(BaseModel):
    """One stored memory shown beside a track on its context page.

    ``created_at_label`` is the same server-rendered relative phrase the history
    rows carry, from the memory's own ``created_at``.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="``conversation_memory.id``")
    memory_type: str = Field(
        description="preference | observation | behavioral_pattern"
    )
    memory_text: str = Field(description="The memory itself")
    created_at: datetime.datetime = Field(description="When the memory was written")
    created_at_label: str = Field(description='Relative time, e.g. "a month ago"')


class TrackContext(BaseModel):
    """What *Open context* opens: one track's identity, features, plays, memories.

    Every part is optional-by-emptiness rather than fabricated: ``features`` is
    ``None`` when the track has no feature row, ``history`` is empty for a track
    with no plays, and ``memories`` is empty when nothing matches.  Those are
    three different absences and the page states each one in its own words.
    """

    model_config = ConfigDict(from_attributes=True)

    track_id: int = Field(description="``tracks.id``")
    name: str = Field(description="Track name")
    artist_name: str = Field(description="Primary artist name")
    genre: str | None = Field(default=None, description="First artist genre tag")
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")
    duration_ms: int | None = Field(default=None, description="Track duration")
    total_plays: int = Field(ge=0, description="All-time plays of this track")
    first_played_at: datetime.datetime | None = Field(
        default=None, description="Earliest play of this track"
    )
    last_played_at: datetime.datetime | None = Field(
        default=None, description="Most recent play of this track"
    )
    last_played_label: str | None = Field(
        default=None, description='Relative time of the last play, e.g. "a day ago"'
    )
    features: TrackFeatureSet | None = Field(
        default=None, description="Audio features, or None when the track has none"
    )
    history: list[PlaybackHistoryRow] = Field(
        default_factory=list, description="The track's latest plays, newest first"
    )
    memories: list[TrackMemory] = Field(
        default_factory=list,
        description="Stored memories that name this track or artist",
    )


class ArtistContext(BaseModel):
    """C-6 · the page a top-artists row links to: one artist in our own terms.

    The split the page renders: ``total_plays``/``first_played_at``/
    ``last_played_at`` are all time (``artists.id`` is not a window), while
    ``period_plays``, ``period_hours``, ``period_tracks`` and ``top_tracks`` are
    counted over ``period_days`` — the window the query named in its own SQL, so
    the page can state which window its numbers came from.  ``period_label`` is
    the period table's own label for that window, never re-derived here.
    """

    model_config = ConfigDict(from_attributes=True)

    artist_id: int = Field(description="``artists.id``")
    name: str = Field(description="Artist name")
    genres: list[str] = Field(
        default_factory=list, description="Genre tags, alphabetical and de-duplicated"
    )
    spotify_id: str | None = Field(
        default=None, description="Real Spotify artist id, when the row has one"
    )
    total_plays: int = Field(ge=0, description="All-time plays of this artist")
    first_played_at: datetime.datetime | None = Field(
        default=None, description="Earliest play of this artist"
    )
    last_played_at: datetime.datetime | None = Field(
        default=None, description="Most recent play of this artist"
    )
    period_days: int = Field(
        ge=1, description="The trailing window the period numbers were counted over"
    )
    period_label: str = Field(
        description="Human label for the window (from the period table)"
    )
    period_plays: int = Field(ge=0, description="Plays within the window")
    period_hours: float = Field(ge=0, description="Hours within the window")
    period_tracks: int = Field(ge=0, description="Distinct tracks played in the window")
    top_tracks: list[TopTrackResponse] = Field(
        default_factory=list,
        description="This artist's most-played tracks within the window",
    )


# ---------------------------------------------------------------------------
# The library grid (D-1)
# ---------------------------------------------------------------------------

#: The three sorts the library sheet offers (D-1).  ``custom`` is the library's
#: own arrangement, ``name`` alphabetical, ``recency`` most recently modified
#: first — the names the sheet's links encode in the URL.
LibrarySort = Literal["custom", "name", "recency"]

#: The filter the sheet offers: everything, the account's own playlists, the
#: playlists it follows.  ``all`` is canonical — the page echoes back the filter
#: it applied, so "no filter" is one of its values rather than a missing one.
LibraryFilter = Literal["all", "owned", "followed"]

#: The two ownership values a card can carry.  ``owned`` is the account's own
#: playlist; ``followed`` is one somebody else curates.  The classification is
#: derived from ``playlist_tracks.added_by`` — the schema stores no owner column
#: — and the derivation, with what it cannot see, is documented on
#: :data:`spotify_ai.db.queries._OWNERSHIP_CTES`.
Ownership = Literal["owned", "followed"]


class LibraryPlaylist(BaseModel):
    """One playlist card in the library grid (D-1).

    ``last_modified`` is ``None`` for the 948 rows the Spotify-API import stored
    without one, and the recency sort is written to place those after the dated
    ones rather than dropping them.

    ``spotify_url`` is the card's link out.  The grid is the front door to
    playlists and the in-app destination (D-2's playlist detail) does not exist
    yet, so a card whose row carries a genuine ``spotify:playlist:<id>`` links to
    the playlist on Spotify and one that carries a synthetic ``local:`` id
    (KI-027) links nowhere — the same rule the search endpoint follows rather
    than a second one.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="``user_playlists.id`` — also the cover's seed")
    name: str = Field(description="Playlist name, as the grid's caption")
    description: str | None = Field(
        default=None, description="Playlist description, when the row has one"
    )
    spotify_url: str | None = Field(
        default=None,
        description="``open.spotify.com`` URL for a real id, ``None`` for a local one",
    )
    track_count: int = Field(
        default=0, ge=0, description="Tracks the playlist was imported with"
    )
    total_duration_ms: int = Field(
        default=0, ge=0, description="Cumulative duration of the playlist's tracks"
    )
    last_modified: datetime.date | None = Field(
        default=None, description="Spotify-side modification date, when known"
    )
    ownership: Ownership = Field(
        default="owned", description="Whether the account owns or follows it"
    )
    image_url: str | None = Field(
        default=None,
        description="Available Spotify artwork URL when the source provides one",
    )


class LibraryCounts(BaseModel):
    """How many playlists each filter shows (D-1).

    These are counts for the **current search**, not for the whole library: a
    chip that says "Followed 19" while the search box says *rock* means "19 of
    the playlists matching *rock*", which is what a filter chip has to mean to be
    useful.  ``total`` is the unfiltered count.
    """

    model_config = ConfigDict(from_attributes=True)

    total: int = Field(default=0, ge=0, description="Playlists matching the search")
    owned: int = Field(default=0, ge=0, description="...that the account owns")
    followed: int = Field(default=0, ge=0, description="...that the account follows")

    def for_filter(self, name: str) -> int:
        """The number the sheet shows for the filter value *name* (D-1).

        The filter vocabulary is ``all``/``owned``/``followed``
        (:data:`spotify_ai.db.queries.LIBRARY_FILTERS`); this model spells the
        first of those ``total`` because a field called ``all`` would shadow a
        builtin.  That one translation lives here, beside the fields, rather than
        as a branch in the template that a fourth filter would have to remember.
        An unknown name raises rather than rendering a blank chip.
        """
        counts = {"all": self.total, "owned": self.owned, "followed": self.followed}
        return counts[name]


class LibraryGrid(BaseModel):
    """The library page's payload: the cards, the counts and the applied state.

    ``sort``, ``filter`` and ``query`` are the *resolved* values — an unknown
    value in the URL resolves to the canonical one and the response says which
    (the discipline ``_period_context`` already uses for the period), so the page
    can mark the active sheet entry and echo a linkable state.
    """

    model_config = ConfigDict(from_attributes=True)

    cards: list[LibraryPlaylist] = Field(default_factory=list)
    counts: LibraryCounts = Field(default_factory=LibraryCounts)
    sort: LibrarySort = "custom"
    filter: LibraryFilter = "all"
    query: str = Field(default="", description="The search term, trimmed")

    @property
    def has_playlists(self) -> bool:
        """Whether the grid has any card; the page's empty state is the negation."""
        return bool(self.cards)


# ---------------------------------------------------------------------------
# Playlist detail (D-2)
# ---------------------------------------------------------------------------


class PlaylistTrackRow(BaseModel):
    """One track in a playlist's ordered list — and the dual-action row's input.

    The projection is deliberately the shape :func:`track_actions` (B-6) reads:
    ``name``, ``artist_name``, ``track_id``, ``spotify_id``, ``spotify_uri``.
    The playlist's own order is ``position``; ``added_at`` is the membership
    row's addition moment, ``None`` for the 271,436 rows the import stored
    without one, and ``added_at_label`` is its server-rendered relative phrase
    — the same treatment the history rows get (C-5), so no script is needed.
    """

    model_config = ConfigDict(from_attributes=True)

    playlist_track_id: int = Field(description="``playlist_tracks.id`` of this row")
    position: int = Field(description="The playlist's own order for this track")
    track_id: int = Field(description="``tracks.id``, for the Open context link")
    name: str = Field(description="Track name")
    artist_name: str = Field(description="Primary artist name")
    genre: str | None = Field(default=None, description="First artist genre tag")
    duration_ms: int | None = Field(
        default=None, description="Track duration, ``None`` when unknown"
    )
    added_at: datetime.datetime | None = Field(
        default=None, description="When the track was added, when known"
    )
    added_at_label: str | None = Field(
        default=None, description='Relative phrase for added_at, e.g. "a month ago"'
    )
    added_by: str | None = Field(
        default=None, description="Spotify user who added the track, when stored"
    )
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")


class PlaylistFeatureAverages(BaseModel):
    """The mean audio features of a playlist's tracks (D-2).

    ``tracks_with_features`` is how many membership rows carried a
    ``track_features`` row; it is *not* the playlist's track count, and the page
    says which of the two the means cover.
    """

    model_config = ConfigDict(from_attributes=True)

    tracks_with_features: int = Field(ge=0, description="Rows the means cover")
    danceability: float = Field(description="0.0-1.0")
    energy: float = Field(description="0.0-1.0")
    loudness: float = Field(description="dB, typically -60 to 0")
    speechiness: float = Field(description="0.0-1.0")
    acousticness: float = Field(description="0.0-1.0")
    instrumentalness: float = Field(description="0.0-1.0")
    liveness: float = Field(description="0.0-1.0")
    valence: float = Field(description="0.0-1.0 musical positivity")
    tempo: float = Field(description="Beats per minute")


class PlaylistDetail(BaseModel):
    """One playlist's metadata plus one ordered page of its tracks (D-2).

    ``ownership`` is the grid's classification, verbatim; ``owner`` names the
    user who added most of the tracks, and ``account`` is the account holder, so
    the page can say *whose* playlist an owned one is rather than only that it is
    owned.

    ``total_duration_ms`` is summed from the tracks' own durations (the stored
    ``user_playlists.total_duration_ms`` is 0 for every row);
    ``track_count`` is counted over the rows that resolve to a track.

    ``next_cursor`` is present only when a full page came back, so "no cursor"
    means "this is the end" — the same contract ``PlaybackHistoryPage`` keeps.
    ``limit`` is the page size that produced ``rows``.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(description="``user_playlists.id``")
    name: str = Field(description="Playlist name")
    description: str | None = Field(default=None, description="Playlist description")
    spotify_id: str | None = Field(
        default=None, description="Real Spotify playlist id, when the row has one"
    )
    spotify_url: str | None = Field(
        default=None, description="``open.spotify.com`` URL, ``None`` for a local id"
    )
    last_modified: datetime.date | None = Field(
        default=None, description="Spotify-side modification date, when known"
    )
    ownership: Ownership = Field(
        default="owned", description="Whether the account owns or follows it"
    )
    owner: str | None = Field(
        default=None, description="Who added most of the tracks, when known"
    )
    account: str | None = Field(
        default=None, description="The account holder's own Spotify user id"
    )
    track_count: int = Field(default=0, ge=0, description="Tracks that resolve")
    total_duration_ms: int = Field(
        default=0, ge=0, description="Summed from the tracks' own durations"
    )
    first_added_at: datetime.datetime | None = Field(
        default=None, description="Earliest addition moment, when known"
    )
    last_added_at: datetime.datetime | None = Field(
        default=None, description="Most recent addition moment, when known"
    )
    feature_averages: PlaylistFeatureAverages | None = Field(
        default=None, description="Mean features, or None when none are measured"
    )
    rows: list[PlaylistTrackRow] = Field(
        default_factory=list, description="This page of tracks, in playlist order"
    )
    next_cursor: str | None = Field(
        default=None, description="Opaque cursor for the next page, or None at the end"
    )
    limit: int = Field(ge=1, description="Page size that produced these rows")
    filtered_count: int | None = Field(
        default=None,
        ge=0,
        description=(
            "Tracks matching the applied D-4 filters, or None when none are applied"
        ),
    )
    image_url: str | None = Field(
        default=None,
        description="Available Spotify artwork URL when the source provides one",
    )

    @property
    def is_owned(self) -> bool:
        """Whether the account owns (and could write) this playlist."""
        return self.ownership == "owned"


# ---------------------------------------------------------------------------
# Playlist insights (D-6)
# ---------------------------------------------------------------------------


class PlaylistPlayCoverage(BaseModel):
    """How much of a playlist the 17 years of play history covers (D-6).

    Every figure is computed in SQL over ``playlist_tracks`` ⋈
    ``listening_history`` **on ``track_id``** — the history carries no playlist
    column, so a play reaches a playlist only through its track.

    ``tracks`` counts the playlist's membership rows (D-2's own count);
    ``distinct_tracks`` counts the different tracks among them, and the play
    figures are per distinct track because that is what the join is keyed by.
    ``never_played_tracks`` is ``distinct_tracks - played_tracks`` in the same
    statement, so the two can never be counted over different sets.
    """

    model_config = ConfigDict(from_attributes=True)

    tracks: int = Field(ge=0, description="Membership rows that resolve to a track")
    distinct_tracks: int = Field(ge=0, description="Different tracks among them")
    played_tracks: int = Field(ge=0, description="Distinct tracks with ≥1 play")
    never_played_tracks: int = Field(
        ge=0, description="Distinct tracks with no play at all"
    )
    total_plays: int = Field(ge=0, description="Plays of this playlist's tracks")
    total_ms_played: int = Field(ge=0, description="Milliseconds played across them")
    first_play_at: datetime.datetime | None = Field(
        default=None, description="Earliest play of any track in the playlist"
    )
    last_play_at: datetime.datetime | None = Field(
        default=None, description="Most recent play of any track in the playlist"
    )
    plays_per_played_track: float = Field(
        ge=0, description="Mean plays over the tracks that were played"
    )
    played_share: float = Field(
        ge=0, le=1, description="played_tracks / distinct_tracks (0 when empty)"
    )


class PlaylistTrackPlay(BaseModel):
    """One track of a playlist and what the history did with it (D-6).

    ``play_count`` is ``0`` and both moments ``None`` for a track no play event
    ever named — the neglected tracks, which this list carries at its end and
    :class:`PlaylistNeglectedTrack` carries on its own.
    """

    model_config = ConfigDict(from_attributes=True)

    track_id: int = Field(description="``tracks.id``, for the Open context link")
    position: int = Field(description="First position this track holds in the playlist")
    name: str = Field(description="Track name")
    artist_name: str = Field(description="Primary artist name")
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")
    duration_ms: int | None = Field(
        default=None, description="Track duration, ``None`` when unknown"
    )
    play_count: int = Field(ge=0, description="Plays of this track, ever")
    ms_played: int = Field(ge=0, description="Milliseconds played, ever")
    first_play_at: datetime.datetime | None = Field(
        default=None, description="First play, ``None`` when never played"
    )
    last_play_at: datetime.datetime | None = Field(
        default=None, description="Last play, ``None`` when never played"
    )


class PlaylistNeglectedTrack(BaseModel):
    """A playlist track the play history never touched (D-6).

    The list this page exists for: computed as the complement of the played set
    over the playlist's own tracks, so a played track cannot be in it.
    """

    model_config = ConfigDict(from_attributes=True)

    track_id: int = Field(description="``tracks.id``, for the Open context link")
    position: int = Field(description="First position this track holds in the playlist")
    name: str = Field(description="Track name")
    artist_name: str = Field(description="Primary artist name")
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")
    duration_ms: int | None = Field(
        default=None, description="Track duration, ``None`` when unknown"
    )


class PlaylistTempoShare(BaseModel):
    """One tempo bucket of a playlist, and its share (D-6).

    The bucket names and their BPM edges are :data:`TEMPO_EDGES`' — the same
    four the library-wide tempo breakdown uses.
    """

    model_config = ConfigDict(from_attributes=True)

    bucket: str = Field(description="Bucket identifier: Slow, Medium, Upbeat, Fast")
    label: str = Field(description="Label with BPM range, e.g. 'Upbeat (120–150 BPM)'")
    track_count: int = Field(ge=0, description="Tracks in this bucket")
    share: float = Field(
        ge=0, le=1, description="track_count / tracks_with_tempo (0 when none)"
    )


class PlaylistMoodShare(BaseModel):
    """One valence/energy quadrant of a playlist, and its share (D-6)."""

    model_config = ConfigDict(from_attributes=True)

    quadrant: str = Field(description="Quadrant name (Happy | Angry | Sad | Chill)")
    track_count: int = Field(ge=0, description="Tracks in this quadrant")
    share: float = Field(
        ge=0, le=1, description="track_count / tracks_with_mood (0 when none)"
    )


class PlaylistArtistShare(BaseModel):
    """One artist's representation in a playlist (D-6)."""

    model_config = ConfigDict(from_attributes=True)

    artist_name: str = Field(description="Artist name, '(unknown)' when unset")
    tracks: int = Field(ge=0, description="Membership rows by this artist")
    share: float = Field(ge=0, le=1, description="tracks / the playlist's rows")


class PlaylistConcentration(BaseModel):
    """How concentrated a playlist is on a few artists (D-6).

    ``herfindahl`` is ``sum(share²)`` over every artist: ``1.0`` when one artist
    holds the playlist, ``1/distinct_artists`` when they are all equal.  It is
    computed in SQL beside the artist list, from the same grouped rows that list
    shows, so the index and the list cannot describe different sets.
    """

    model_config = ConfigDict(from_attributes=True)

    distinct_artists: int = Field(
        default=0, ge=0, description="Artists the playlist names"
    )
    tracks: int = Field(
        default=0, ge=0, description="Membership rows those artists hold"
    )
    top_artist: str | None = Field(
        default=None, description="The artist with the most tracks"
    )
    top_tracks: int = Field(default=0, ge=0, description="Tracks that artist holds")
    top_share: float = Field(
        default=0, ge=0, le=1, description="top_tracks / tracks (0 when empty)"
    )
    herfindahl: float = Field(
        default=0, ge=0, le=1, description="sum(share²), 1.0 = one artist only"
    )


class PlaylistInsights(BaseModel):
    """A playlist crossed with the play history (roadmap **D-6**).

    ``coverage`` says how much of the playlist the history covers;
    ``feature_averages`` is D-2's mean-features block over the same tracks;
    ``tempo`` and ``mood`` are the distributions over the feature-bearing ones,
    each with its own explicit denominator; ``artists`` and ``concentration``
    say who the playlist is made of; ``most_played`` carries the first and last
    play per track; and ``neglected`` is the tracks with no play at all.

    Every number here is the value of a column of one of the D-6 statements —
    nothing is recomputed in Python from another field, so each figure can be
    traced back to the query that produced it.
    """

    model_config = ConfigDict(from_attributes=True)

    playlist_id: int = Field(description="``user_playlists.id``")
    name: str = Field(description="Playlist name")
    coverage: PlaylistPlayCoverage = Field(description="The ⋈ track_id coverage")
    feature_averages: PlaylistFeatureAverages | None = Field(
        default=None, description="D-2's mean features, or None when unmeasured"
    )
    tempo: list[PlaylistTempoShare] = Field(
        default_factory=list,
        description="The tempo buckets, in TEMPO_EDGES order, empty buckets included",
    )
    tracks_with_tempo: int = Field(ge=0, description="Denominator of the tempo shares")
    mood: list[PlaylistMoodShare] = Field(
        default_factory=list,
        description="The four quadrants, in MOOD_QUADRANTS order",
    )
    tracks_with_mood: int = Field(ge=0, description="Denominator of the mood shares")
    artists: list[PlaylistArtistShare] = Field(
        default_factory=list, description="Most-represented artists, first"
    )
    concentration: PlaylistConcentration = Field(description="The artist concentration")
    most_played: list[PlaylistTrackPlay] = Field(
        default_factory=list, description="Tracks by play count, most played first"
    )
    neglected: list[PlaylistNeglectedTrack] = Field(
        default_factory=list,
        description="Tracks with no play at all, in playlist order",
    )
    limit: int = Field(ge=1, description="List size that produced these rows")


# ---------------------------------------------------------------------------
# Artist discography (E-3)
# ---------------------------------------------------------------------------


class DiscographyArtistChoice(BaseModel):
    """One artist the discography surface can be asked about (E-3).

    Carries what the choice needs and nothing more, so the picker is one
    statement: how much of the artist's catalogue we hold (``track_count``,
    ``album_count``), how much of it the owner has heard (``plays``,
    ``last_played_at``), and the genre tags the row shows.
    """

    model_config = ConfigDict(from_attributes=True)

    artist_id: int = Field(description="``artists.id``, the discography's own key")
    name: str = Field(description="Artist name")
    genres: list[str] = Field(default_factory=list, description="Genre tags, sorted")
    spotify_id: str | None = Field(
        default=None, description="Real Spotify artist id, when the row has one"
    )
    track_count: int = Field(default=0, ge=0, description="Tracks of theirs we hold")
    album_count: int = Field(default=0, ge=0, description="Albums we hold a track from")
    plays: int = Field(default=0, ge=0, description="Plays of theirs, all time")
    last_played_at: datetime.datetime | None = Field(
        default=None, description="Most recent play, ``None`` when never played"
    )


class DiscographyTrackRow(BaseModel):
    """One track of an artist's catalogue, with its three marks (E-3).

    ``name``/``artist_name``/``track_id``/``spotify_id``/``spotify_uri`` are the
    projection :func:`track_actions` (B-6) reads, so a discography row carries the
    same dual-action row as a history or playlist row.

    The marks are three separate facts — ``owned`` (in a playlist the account
    owns), ``liked`` (in ``saved_tracks``) and ``plays`` (whose zero *is* "never
    played here") — plus ``has_features``, which the coverage statement counts
    rather than any row needing.  ``album_id``/``album_name`` are ``None`` for
    the 567 tracks this catalogue holds without an album.
    """

    model_config = ConfigDict(from_attributes=True)

    track_id: int = Field(description="``tracks.id``, for the Open context link")
    name: str = Field(description="Track name")
    artist_name: str = Field(description="Primary artist name, for the action row")
    album_id: int | None = Field(default=None, description="``albums.id``, when held")
    album_name: str | None = Field(default=None, description="Album name, when held")
    album_spotify_uri: str | None = Field(
        default=None, description="The album's stored URI, as the row read it"
    )
    album_saved: bool = Field(
        default=False, description="The row's album is in ``saved_albums``"
    )
    spotify_id: str | None = Field(
        default=None,
        description="Real Spotify track id (KI-027: not every row has one)",
    )
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")
    duration_ms: int | None = Field(default=None, description="Duration, when known")
    liked: bool = Field(default=False, description="In ``saved_tracks``")
    owned: bool = Field(default=False, description="In a playlist the account owns")
    plays: int = Field(default=0, ge=0, description="Plays here, all time")
    first_played_at: datetime.datetime | None = Field(default=None)
    last_played_at: datetime.datetime | None = Field(default=None)
    has_features: bool = Field(
        default=False, description="Has a ``track_features`` row"
    )

    @property
    def played(self) -> bool:
        """Whether this track has ever been played here — the third mark.

        Derived, never stored twice: a row with ``plays == 0`` and a row marked
        ``played`` cannot disagree because there is only one number.
        """
        return self.plays > 0


class DiscographyAlbum(BaseModel):
    """One album of a discography, with its tracks in the discography's order (E-3).

    ``album_id`` is ``None`` for the tracks that carry no album; they form one
    group of their own rather than being attached to an album that is not
    theirs.  ``saved`` is ``saved_albums`` for this album — the album-level half
    of "already owned".
    """

    model_config = ConfigDict(from_attributes=True)

    album_id: int | None = Field(default=None, description="``albums.id``, or None")
    name: str | None = Field(
        default=None, description="Album name; None for the album-less group"
    )
    spotify_url: str | None = Field(
        default=None, description="``open.spotify.com`` URL, when the album has an id"
    )
    saved: bool = Field(default=False, description="In ``saved_albums``")
    rows: list[DiscographyTrackRow] = Field(
        default_factory=list, description="Its tracks, in the discography's order"
    )

    @property
    def track_count(self) -> int:
        """How many of this album's tracks we hold."""
        return len(self.rows)

    @property
    def total_duration_ms(self) -> int:
        """The group's length, summed from the tracks' own durations."""
        return sum(row.duration_ms or 0 for row in self.rows)


class DiscographyCoverage(BaseModel):
    """Everything the surface knows about its own completeness (E-3).

    This is the object behind the criterion *"coverage gaps (missing catalog)
    are stated, not hidden"*, so every number that could be mistaken for "the
    whole artist" has a companion that qualifies it:

    * ``tracks``/``albums``/``plays``/``duration_ms`` are **exhaustive** — the
      artist's whole row set in our catalogue, counted before any limit;
    * ``listed_tracks`` and ``truncated`` say how much of it this page renders,
      so a capped list can never look like a complete one;
    * ``liked``/``owned``/``played``/``with_features``/``with_spotify_id`` and
      ``albums_saved`` are counted **over the listed rows** (the page says so),
      because they are read off the rows the reader is looking at;
    * ``release_date_available`` and ``order_keys`` are the ordering rule this
      render was produced under — the criterion's *"documented tie-break"*,
      carried on the payload rather than restated in the template.
    """

    model_config = ConfigDict(from_attributes=True)

    tracks: int = Field(ge=0, description="Every track of the artist we hold")
    albums: int = Field(ge=0, description="Albums we hold a track from")
    tracks_without_album: int = Field(
        ge=0, description="Tracks of theirs with no album in our catalogue"
    )
    plays: int = Field(ge=0, description="Their plays here, all time")
    duration_ms: int = Field(ge=0, description="The whole catalogue's length")
    listed_tracks: int = Field(ge=0, description="Rows this page renders")
    truncated: bool = Field(
        default=False, description="Whether the limit cut the list short"
    )
    release_date_available: bool = Field(
        default=False, description="Whether the ordering's leading key exists"
    )
    order_keys: tuple[str, ...] = Field(
        default_factory=tuple, description="The ORDER BY keys actually applied"
    )
    liked: int = Field(default=0, ge=0, description="Listed rows in ``saved_tracks``")
    owned: int = Field(
        default=0, ge=0, description="Listed rows in a playlist the account owns"
    )
    played: int = Field(default=0, ge=0, description="Listed rows played at least once")
    with_features: int = Field(default=0, ge=0, description="Listed rows with features")
    with_spotify_id: int = Field(
        default=0, ge=0, description="Listed rows a Spotify playlist could take"
    )
    albums_saved: int = Field(
        default=0, ge=0, description="Listed albums in ``saved_albums``"
    )


class DiscographyPlaylistEntry(BaseModel):
    """One track in the ordered list a playlist would be built from (E-3)."""

    model_config = ConfigDict(from_attributes=True)

    position: int = Field(ge=1, description="1-based position in the list")
    track_id: int = Field(description="``tracks.id``")
    name: str = Field(description="Track name")
    artist_name: str = Field(description="Artist name")
    spotify_id: str = Field(description="Real Spotify track id — the entry's payload")
    spotify_uri: str = Field(description="``spotify:track:<id>`` as stored")
    duration_ms: int | None = Field(default=None)


class DiscographyPlaylist(BaseModel):
    """The ordered list this surface builds — *described*, not written (E-3).

    E-3's row says "build a playlist of an artist's full discography" and the
    phase's rule is that creation is preview-first: writing the playlist belongs
    to **D-3** (in-app) and **D-9** (Spotify, behind ``A-11``'s scope check),
    neither of which is this item.  So the surface renders the payload those
    items would send, with its own counts, and says whose change the write is.

    ``entries`` hold only tracks with a genuine Spotify id, in the discography's
    order — the same order the page drew — and ``omitted`` names the ones
    without one, because a playlist that silently dropped tracks would be a
    smaller playlist than the header claims.
    """

    model_config = ConfigDict(from_attributes=True)

    entries: list[DiscographyPlaylistEntry] = Field(default_factory=list)
    omitted: list[str] = Field(
        default_factory=list, description="Tracks with no Spotify id, by name"
    )
    total_duration_ms: int = Field(default=0, ge=0)

    @property
    def track_count(self) -> int:
        """How many tracks the playlist would hold."""
        return len(self.entries)

    @property
    def omitted_count(self) -> int:
        """How many listed tracks could not be added."""
        return len(self.omitted)


class Discography(BaseModel):
    """One artist's discography as the surface renders it (E-3).

    ``rows`` is the same tracks the ``albums`` groups hold, flat and in the
    statement's order: the page renders the groups, the playlist preview and the
    tests read the flat list, and both come from one read so they cannot
    disagree about the order or the marks.

    ``None`` from the service means "the catalogue has no such artist" (a 404);
    an artist we hold no track for is a ``Discography`` with ``coverage.tracks``
    of 0 and its own sentence.
    """

    model_config = ConfigDict(from_attributes=True)

    artist_id: int = Field(description="``artists.id``")
    name: str = Field(description="Artist name")
    genres: list[str] = Field(default_factory=list, description="Genre tags, sorted")
    spotify_id: str | None = Field(default=None, description="Real Spotify artist id")
    spotify_url: str | None = Field(
        default=None, description="``open.spotify.com`` artist URL, when real"
    )
    first_played_at: datetime.datetime | None = Field(default=None)
    last_played_at: datetime.datetime | None = Field(default=None)
    albums: list[DiscographyAlbum] = Field(
        default_factory=list, description="The albums, in the discography's order"
    )
    rows: list[DiscographyTrackRow] = Field(
        default_factory=list, description="The same tracks, flat and ordered"
    )
    coverage: DiscographyCoverage = Field(description="What is held and what is not")
    playlist: DiscographyPlaylist = Field(description="The list a playlist would take")
    limit: int = Field(ge=1, description="Row limit that produced ``rows``")


# ---------------------------------------------------------------------------
# Similar songs (E-2) — the seed, its ranked candidates, the chooser
# ---------------------------------------------------------------------------


class SimilarSeedTrack(BaseModel):
    """The track a *Similar songs* list hangs off (IMG-11), and what it can seed.

    ``has_features`` is the ranking prerequisite — a normalised 12-d
    ``feature_vector_norm`` (migration 011) — and ``has_vibe`` says whether the
    seed itself carries one of B-10's 128-d vectors.  Both are stated on the
    screen: a seed without features cannot produce a list, and a seed without a
    vector is ranked on features alone, which is a different claim from a
    failed query.
    """

    model_config = ConfigDict(from_attributes=True)

    track_id: int = Field(description="``tracks.id``")
    name: str = Field(description="Track name")
    artist_name: str = Field(default="", description="Primary artist name")
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")
    duration_ms: int | None = Field(default=None, description="Duration, when known")
    has_features: bool = Field(
        default=False,
        description=(
            "Whether a usable 12-d feature vector exists (not NULL and not "
            "degenerate), which is what the ranking needs"
        ),
    )
    has_vibe: bool = Field(
        default=False, description="Whether a 128-d vibe vector exists"
    )


class SimilarTrack(BaseModel):
    """One ranked row of the *Similar songs* list, with the reason it is there.

    The projection is what :func:`track_actions` (B-6) reads — ``name``,
    ``artist_name``, ``track_id``, ``spotify_id``, ``spotify_uri`` — plus the
    two terms that ranked it (``feature_similarity``, ``vibe_similarity``), the
    four audio features the mood list filters on, and ``why``: the row's own
    sentence naming the evidence (E-2's third criterion).
    """

    model_config = ConfigDict(from_attributes=True)

    track_id: int = Field(description="``tracks.id``, for the Open context link")
    name: str = Field(description="Track name")
    artist_name: str = Field(default="", description="Primary artist name")
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")
    duration_ms: int | None = Field(default=None, description="Duration, when known")
    feature_similarity: float = Field(
        description="Cosine between the two 12-d normalised feature vectors"
    )
    vibe_similarity: float | None = Field(
        default=None,
        description="Cosine between the two 128-d vectors, when both exist",
    )
    score: float = Field(description="Ranking score: feature + weight * vibe")
    why: str = Field(description="Why this row is here, naming its evidence")
    energy: float | None = Field(default=None, description="energy, when stored")
    valence: float | None = Field(default=None, description="valence, when stored")
    danceability: float | None = Field(
        default=None, description="danceability, when stored"
    )
    instrumentalness: float | None = Field(
        default=None, description="instrumentalness, when stored"
    )


class VibeCoverage(BaseModel):
    """How much of the catalogue the vibe term could speak about (B-10, KI-009)."""

    with_vectors: int = Field(default=0, ge=0, description="Tracks with a vibe vector")
    tracks: int = Field(default=0, ge=0, description="Tracks in the catalogue")

    @property
    def percentage(self) -> float:
        """The share of the catalogue B-10's backfill has reached."""
        return round(100.0 * self.with_vectors / self.tracks, 2) if self.tracks else 0.0


class SimilarSongs(BaseModel):
    """The whole answer behind ``/discover/similar`` for one seed and mood.

    ``rows`` empty is a state, not a failure: ``empty_reason`` says which of the
    two absences it is (the seed has no features, or the mood's cut-off left
    nothing), and a *read* that failed is neither — the page renders its
    degraded state for that (``db_offline``), as every B-4 surface does.
    """

    model_config = ConfigDict(from_attributes=True)

    seed: SimilarSeedTrack = Field(description="The track the list is seeded by")
    mood: str = Field(description="The mood slug this list was filtered by")
    mood_label: str = Field(description="The mood's name, as IMG-12 spells it")
    mood_predicate: str = Field(description="The cut-off, in the screen's own words")
    rows: list[SimilarTrack] = Field(
        default_factory=list, description="Ranked rows, best first"
    )
    empty_reason: str | None = Field(
        default=None, description="Why there are no rows, when there are none"
    )
    coverage: VibeCoverage = Field(
        default_factory=VibeCoverage, description="B-10's reach, as a live count"
    )
    limit: int = Field(default=25, ge=1, description="How many rows were asked for")


class SeedPick(BaseModel):
    """One track the chooser offers as a seed, and why it is offered."""

    model_config = ConfigDict(from_attributes=True)

    track_id: int = Field(description="``tracks.id``, the seed value in the URL")
    name: str = Field(description="Track name")
    artist_name: str = Field(default="", description="Primary artist name")
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")
    duration_ms: int | None = Field(default=None, description="Duration, when known")
    plays: int | None = Field(
        default=None, description="Lifetime plays, for the most-played list"
    )


class SeedPicks(BaseModel):
    """The chooser's rows: a search's matches, or the most-played tracks."""

    query: str = Field(default="", description="What was typed, verbatim")
    picks: list[SeedPick] = Field(default_factory=list, description="Seeds to choose")


# ---------------------------------------------------------------------------
# E-7 · Mood DJ / vibe radio — the session, its picks and the loop
# ---------------------------------------------------------------------------


class MoodDjPick(BaseModel):
    """One place in a Mood DJ stream, with the score that earned it and the why.

    The projection is what :func:`track_actions` reads — ``track_id``, ``name``,
    ``artist_name``, ``spotify_uri`` — plus the session's own arithmetic:
    ``base_score`` is E-2's ranking number, ``score`` is the number that ordered
    this stream (the base score minus any demotion), and ``penalty`` is the part
    of it this session's skips removed.  ``why`` is the sentence the row owes
    the owner, and it names the demotion when there is one.
    """

    model_config = ConfigDict(from_attributes=True)

    position: int = Field(ge=1, description="1-based place in the session")
    track_id: int = Field(description="``tracks.id``, what the Skip row carries")
    name: str = Field(description="Track name")
    artist_id: int | None = Field(default=None, description="``tracks.artist_id``")
    artist_name: str = Field(default="", description="Primary artist name")
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")
    duration_ms: int | None = Field(default=None, description="Duration, when known")
    feature_similarity: float = Field(
        description="Cosine between the two 12-d normalised feature vectors"
    )
    vibe_similarity: float | None = Field(
        default=None,
        description="Cosine between the two 128-d vectors, when both exist",
    )
    base_score: float = Field(description="E-2's score: feature + weight * vibe")
    score: float = Field(description="Session score: base_score minus the penalty")
    penalty: float = Field(
        default=0.0,
        ge=0.0,
        description="How much this session's skips removed from base_score",
    )
    why: str = Field(description="Why this pick is here, naming its evidence")
    energy: float | None = Field(default=None, description="energy, when stored")
    valence: float | None = Field(default=None, description="valence, when stored")
    danceability: float | None = Field(
        default=None, description="danceability, when stored"
    )
    instrumentalness: float | None = Field(
        default=None, description="instrumentalness, when stored"
    )

    @property
    def demoted(self) -> bool:
        """Whether the loop moved this pick's score."""
        return self.penalty > 0.0


class MoodDjStream(BaseModel):
    """The whole answer behind ``/discover/mood-dj`` for one session.

    ``rows`` empty is a state, not a failure: ``empty_reason`` says which
    absence it is (the mood's cut-off left nothing, every candidate has been
    skipped, or the seed cannot seed at all), and a *read* that failed is
    neither — the page renders its degraded state for that (``db_offline``), as
    every B-4 surface does.
    """

    model_config = ConfigDict(from_attributes=True)

    seed: SimilarSeedTrack = Field(description="The track the stream is seeded by")
    mood: str = Field(description="The mood slug this session was filtered by")
    mood_label: str = Field(description="The mood's name, as IMG-12 spells it")
    mood_predicate: str = Field(description="The cut-off, in the screen's own words")
    rows: list[MoodDjPick] = Field(
        default_factory=list, description="The stream's picks, best first"
    )
    empty_reason: str | None = Field(
        default=None, description="Why there are no picks, when there are none"
    )
    length: int = Field(default=12, ge=1, description="The session length asked for")
    skipped_track_ids: list[int] = Field(
        default_factory=list, description="Tracks this session has skipped, in order"
    )
    skipped_artist_ids: list[int] = Field(
        default_factory=list,
        description="The distinct artists behind the skipped tracks (the demotion's key)",
    )
    coverage: VibeCoverage = Field(
        default_factory=VibeCoverage, description="B-10's reach, as a live count"
    )


# ---------------------------------------------------------------------------
# D-3 · Create similar — the proposed playlist and its source
# ---------------------------------------------------------------------------


class CreateSimilarSource(BaseModel):
    """What a proposed playlist was generated *from* — one track, or a playlist.

    The item's row is *"from a playlist (or one track)"*, so the source is one
    of two shapes and ``kind`` says which.  ``name``/``artist_name`` name a seed;
    a playlist carries its own name and, because the source read is capped at
    ``SOURCE_TRACK_LIMIT``, the *whole* row count beside the number of rows that
    actually fed the centroid — the truncation is stated, never silent.

    ``with_features`` and ``with_vibe`` are the source's own coverage: how many
    of its tracks carried the 12-d vector the ranking needs and the 128-d vector
    that widens it.  ``has_vibe`` is whether the **centroid** has a 128-d vector
    at all, which is the fact that decides whether the vibe term applied to
    *every* row or to none.
    """

    model_config = ConfigDict(from_attributes=True)

    kind: str = Field(description="``seed`` or ``playlist``")
    name: str = Field(default="", description="The seed's name, or the playlist's")
    artist_name: str = Field(
        default="", description="The seed's artist, when it is one"
    )
    track_id: int | None = Field(default=None, description="``tracks.id``, for a seed")
    playlist_id: int | None = Field(
        default=None, description="``user_playlists.id``, for a playlist"
    )
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")
    duration_ms: int | None = Field(
        default=None, description="The seed's duration, when it is one"
    )
    track_count: int = Field(
        default=0, ge=0, description="Source tracks the centroid was made of"
    )
    playlist_rows: int | None = Field(
        default=None, ge=0, description="The playlist's whole row count, before the cap"
    )
    truncated: bool = Field(
        default=False, description="Whether the source read hit its own cap"
    )
    with_features: int = Field(
        default=0, ge=0, description="Source tracks with a usable 12-d vector"
    )
    with_vibe: int = Field(
        default=0, ge=0, description="Source tracks with a 128-d vibe vector"
    )
    has_vibe: bool = Field(
        default=False, description="Whether the centroid itself carries a vibe vector"
    )


class CreateSimilarRow(BaseModel):
    """One track of the proposed playlist, with every term that put it there.

    The projection is what :func:`track_actions` (B-6) reads (``name``,
    ``artist_name``, ``track_id``, ``spotify_id``, ``spotify_uri``) plus the
    three terms of the score — ``feature_similarity`` and ``vibe_similarity``
    (E-2's rule, measured against the source's centroid) and ``taste_affinity``
    (the taste model's own artist affinity) — the four audio features the mood
    list filters on, and ``why``: the row's sentence naming all of it.

    ``score`` is the row's final rank, so a test can recompute it from the row's
    own fields rather than trust the ordering.
    """

    model_config = ConfigDict(from_attributes=True)

    track_id: int = Field(description="``tracks.id``, for the Open context link")
    name: str = Field(description="Track name")
    artist_name: str = Field(default="", description="Primary artist name")
    artist_id: int | None = Field(
        default=None, description="``artists.id`` the taste term was read for"
    )
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")
    duration_ms: int | None = Field(default=None, description="Duration, when known")
    feature_similarity: float = Field(
        description="Cosine between the row's 12-d vector and the source's centroid"
    )
    vibe_similarity: float | None = Field(
        default=None,
        description="Cosine to the centroid's 128-d vector, when both exist",
    )
    taste_affinity: float = Field(
        default=0.0, description="The taste model's artist affinity, 0..1"
    )
    score: float = Field(
        description="feature + VIBE_WEIGHT * vibe + TASTE_WEIGHT * taste"
    )
    why: str = Field(description="Why this row is here, naming its evidence")
    energy: float | None = Field(default=None, description="energy, when stored")
    valence: float | None = Field(default=None, description="valence, when stored")
    danceability: float | None = Field(
        default=None, description="danceability, when stored"
    )
    instrumentalness: float | None = Field(
        default=None, description="instrumentalness, when stored"
    )


class CreateSimilarPlan(BaseModel):
    """The whole answer behind ``/recommend/similar`` — a *proposed* playlist.

    ``rows`` empty is a state, not a failure, and ``empty_reason`` says which of
    the two absences it is (the source has no usable vector, or the mood's
    cut-off left nothing) — a *read* that failed is neither and renders the
    page's degraded state, as every B-4 surface does.

    ``handed_tracks`` and ``handed_note`` are E-2's handoff, disclosed: the
    button hands over its own ranked list, and this preview regenerates rather
    than copies it, so the count is stated and the difference is admitted.

    ``profile_version`` is the taste profile the third term was read from, or
    ``None`` when none is stored — in which case ``profile_note`` says the term
    was neutral for every row instead of leaving the owner to wonder why the
    numbers all read zero.
    """

    model_config = ConfigDict(from_attributes=True)

    source: CreateSimilarSource = Field(description="What the list was generated from")
    mood: str = Field(description="The mood slug this list was filtered by")
    mood_label: str = Field(description="The mood's name, as IMG-12 spells it")
    mood_predicate: str = Field(description="The cut-off, in the screen's own words")
    rows: list[CreateSimilarRow] = Field(
        default_factory=list, description="Proposed rows, best first"
    )
    empty_reason: str | None = Field(
        default=None, description="Why there are no rows, when there are none"
    )
    coverage: VibeCoverage = Field(
        default_factory=VibeCoverage, description="B-10's reach, as a live count"
    )
    limit: int = Field(default=25, ge=1, description="How many rows were asked for")
    handed_tracks: int = Field(
        default=0, ge=0, description="Tracks E-2's handoff carried, if any"
    )
    handed_note: str | None = Field(
        default=None, description="What the preview says about that handoff"
    )
    profile_version: int | None = Field(
        default=None, description="The taste profile the taste term came from"
    )
    profile_note: str | None = Field(
        default=None, description="Why the taste term is neutral, when it is"
    )
    taste_weight: float = Field(
        default=0.25, description="The taste term's weight, stated on the screen"
    )
    source_track_limit: int = Field(
        default=200, ge=1, description="The source read's own cap"
    )

    @property
    def total_ms(self) -> int:
        """The proposed playlist's length, summed from the rows themselves."""
        return sum(int(row.duration_ms or 0) for row in self.rows)

    @property
    def duration_label(self) -> str:
        """That length in words (``1.2 h``), reusing the ingest-health formatter."""
        from spotify_ai.services.ingest_health import format_duration

        return format_duration(round(self.total_ms / 1000))


# ---------------------------------------------------------------------------
# Year in review (C-12)
# ---------------------------------------------------------------------------


class YearReviewMonth(BaseModel):
    """One month of a reviewed year, with the bar width its plays earn.

    ``share`` is ``plays / max(plays)`` over the year's own months — C-2's
    proportional-bar rule, computed once in
    :mod:`spotify_ai.analytics.year_review` so the page and the exported image
    draw the same widths.  A month with no plays is present with zeroes: the
    chart shows the quiet months rather than renumbering itself.
    """

    model_config = ConfigDict(from_attributes=True)

    month: int = Field(ge=1, le=12, description="Month number, 1 = January")
    label: str = Field(description="Short month label, e.g. ``Jan``")
    plays: int = Field(ge=0, description="Plays in this month of the year")
    hours: float = Field(ge=0, description="Hours listened in this month")
    share: float = Field(
        ge=0, le=1, description="``plays / max(plays)`` over the year's months"
    )


class YearReviewYear(BaseModel):
    """One year the picker can offer, with what it holds.

    ``has_data`` is read from the database, not inferred from the year: the
    offered list always includes the years C-12 promises, and a year in it with
    no plays is shown as such rather than being hidden or rendered with a
    placeholder.
    """

    model_config = ConfigDict(from_attributes=True)

    year: int = Field(description="Calendar year")
    plays: int = Field(ge=0, description="Plays in this year")
    hours: float = Field(ge=0, description="Hours listened in this year")
    active_days: int = Field(ge=0, description="Days with at least one play")
    has_data: bool = Field(description="Whether the database holds any play")
    promised: bool = Field(
        description="Whether C-12 promises a review for this year (2009–2026)"
    )


class YearInReview(BaseModel):
    """C-12 · one calendar year, everything the page and the export render.

    The payload is the single source for both renderers: the page draws it as
    HTML, the export draws the *same object* as an image or a PDF, so the two can
    never disagree about a number.  ``has_data`` is what the empty state keys on,
    and ``empty_message`` is the honest sentence that state shows
    (:func:`spotify_ai.analytics.year_review.empty_sentence`) — a year this app
    holds nothing for renders that sentence, never a fabricated row.

    ``top_artists`` / ``top_tracks`` / ``top_genres`` are always the *year's own*
    rows (a calendar-year window, not a trailing one), and each carries the id
    its row links to.  ``years`` is the picker, newest first, and
    ``first_year``/``last_year`` are its bounds.
    """

    model_config = ConfigDict(from_attributes=True)

    year: int = Field(description="The year being reviewed")
    window_label: str = Field(
        description="The window in words, e.g. ``1 Jan – 31 Dec 2024``"
    )
    timezone: str = Field(description="Display timezone the year was counted in")
    promised: bool = Field(description="Whether C-12 promises this year (2009–2026)")
    has_data: bool = Field(description="Whether the year holds any play at all")
    empty_message: str = Field(
        description="The honest sentence an empty year shows (empty when it has data)"
    )
    headline_sentence: str = Field(
        description="The year in one sentence, from the numbers below"
    )
    total_plays: int = Field(default=0, ge=0, description="Plays in the year")
    total_hours: float = Field(default=0, ge=0, description="Hours listened")
    active_days: int = Field(default=0, ge=0, description="Days with a play")
    unique_artists: int = Field(default=0, ge=0, description="Distinct artists played")
    unique_tracks: int = Field(default=0, ge=0, description="Distinct tracks played")
    skipped_plays: int = Field(default=0, ge=0, description="Plays marked skipped")
    skip_rate: float = Field(
        default=0.0, ge=0, le=1, description="``skipped_plays / total_plays``"
    )
    months: list[YearReviewMonth] = Field(
        default_factory=list, description="All twelve months, gaps included"
    )
    top_artists: list[TopArtistResponse] = Field(
        default_factory=list, description="The year's most-played artists"
    )
    top_tracks: list[TopTrackResponse] = Field(
        default_factory=list, description="The year's most-played tracks"
    )
    top_genres: list[GenreDistribution] = Field(
        default_factory=list, description="The year's most-played genres"
    )
    years: list[YearReviewYear] = Field(
        default_factory=list, description="The picker's years, newest first"
    )
    first_year: int = Field(description="Oldest year the picker offers")
    last_year: int = Field(description="Newest year the picker offers")


# ---------------------------------------------------------------------------
# Explore genres (E-4)
# ---------------------------------------------------------------------------


class GenrePlayCount(BaseModel):
    """One genre in the library, with the owner's own play count in it (E-4).

    ``plays`` is counted the way ``get_genre_distribution`` counts it: a play
    contributes once per tag its artist carries, so two genres of the same
    artist both count the play.  The counts overlap by construction — which is
    why no ``percentage`` field exists here.  A share of a set of overlapping
    counts adds up to more than 100 % and would be a fabricated denominator.
    """

    model_config = ConfigDict(from_attributes=True)

    genre: str = Field(description="The genre tag, as the artists' rows write it")
    plays: int = Field(ge=0, description="The owner's plays in this genre")
    hours: float = Field(default=0.0, description="Hours listened in this genre")
    artists: int = Field(
        default=0, ge=0, description="How many of the owner's artists carry the tag"
    )


class GenreAffinityArtist(BaseModel):
    """One of the owner's top artists in a genre, ranked by their own plays.

    ``plays`` is plays *in this genre*, not the artist's lifetime plays: the
    playlist's weight is what the owner actually listens to inside the genre
    they picked (E-4: *seeded by the owner's own affinity*).
    """

    model_config = ConfigDict(from_attributes=True)

    artist_id: int = Field(description="``artists.id``")
    name: str = Field(description="Artist name")
    plays: int = Field(ge=0, description="The owner's plays in this genre")


class GenrePlaylistTrack(BaseModel):
    """One row of a genre's generated playlist, with the evidence that put it there.

    The projection is what :func:`track_actions` (B-6) reads (``name``,
    ``artist_name``, ``track_id``, ``spotify_id``, ``spotify_uri``) plus the two
    numbers the weighting is made of — the artist's plays in the genre and the
    track's own plays — and ``why``: the row's sentence naming them (the same
    honesty E-2's rows carry).
    """

    model_config = ConfigDict(from_attributes=True)

    track_id: int = Field(description="``tracks.id``, for the Open context link")
    name: str = Field(description="Track name")
    artist_name: str = Field(default="", description="Primary artist name")
    artist_id: int = Field(description="``artists.id`` the row was drawn from")
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")
    duration_ms: int | None = Field(default=None, description="Duration, when known")
    artist_plays: int = Field(
        ge=0, description="The artist's plays in this genre — the row's weight"
    )
    track_plays: int = Field(ge=0, description="The track's own plays, possibly 0")
    why: str = Field(description="Why this row is here, in its own numbers")


class GenreExclusion(BaseModel):
    """The genreless played artists E-4 excludes, and the count that says so.

    E-4's third acceptance criterion: *artists with no genre are excluded and
    the exclusion count is shown*.  The exclusion is structural — a genre's
    playlist is built from artists that carry that genre, so an artist with no
    tags cannot enter one — and this is the number it costs: the played artists
    (at the same play floor F-13 uses) whose ``artists.genres`` is empty, which
    is KI-011's 1,620-and-falling queue read live.
    """

    model_config = ConfigDict(from_attributes=True)

    genreless_artists: int = Field(
        default=0, ge=0, description="Played artists with no genre at all (KI-011)"
    )
    played_artists: int = Field(
        default=0, ge=0, description="Played artists the same floor admits"
    )
    min_plays: int = Field(
        default=1, ge=1, description="The play floor both counts were taken at"
    )

    @property
    def percentage(self) -> float:
        """The share of the owner's played artists no genre can reach."""
        if not self.played_artists:
            return 0.0
        return round(100.0 * self.genreless_artists / self.played_artists, 2)


class GenreExplore(BaseModel):
    """The whole answer behind ``/discover/genres`` for one chosen genre (E-4).

    Every genre carries the owner's play count (:class:`GenrePlayCount`); the
    chosen genre also carries its top artists and the playlist weighted toward
    them; and :class:`GenreExclusion` states what the genre work cannot reach.
    ``query`` is the name of the SQL builder the list was read from, printed on
    the screen the way C-13's charts print theirs.

    ``empty_reason`` distinguishes the three absences the surface must not
    confuse: nothing has been picked yet (``genre is None``), a genre was
    picked that this library has no plays in, and a read that failed — which is
    none of these and renders the page's degraded state instead.
    """

    model_config = ConfigDict(from_attributes=True)

    genre: str | None = Field(default=None, description="The genre picked, if any")
    genres: list[GenrePlayCount] = Field(
        default_factory=list, description="Every genre, most plays first"
    )
    top_artists: list[GenreAffinityArtist] = Field(
        default_factory=list, description="The owner's top artists in the genre"
    )
    playlist: list[GenrePlaylistTrack] = Field(
        default_factory=list, description="The generated playlist, weighted by affinity"
    )
    exclusion: GenreExclusion = Field(
        default_factory=GenreExclusion,
        description="The genreless played artists no genre can reach (KI-011)",
    )
    query: str = Field(
        default="", description="The SQL builder the genre list was read from"
    )
    empty_reason: str | None = Field(
        default=None, description="Why there is no playlist, when there is none"
    )
    limit: int = Field(default=25, ge=1, description="How many tracks were asked for")


# ---------------------------------------------------------------------------
# Releases (E-6) — new albums and singles from the followed artists
# ---------------------------------------------------------------------------


class ReleaseRow(BaseModel):
    """One stored release, scored against the taste profile and deduplicated.

    Every number a row prints is one the statement computed *for that row*: the
    two signals, the affinity rank and play count behind the artist term, the
    genre the genre term came from, and the count of tracks we already hold from
    the album.  ``why`` is those numbers in words
    (``services/releases.explain``), so the row names its evidence instead of
    asserting a rank.
    """

    model_config = ConfigDict(from_attributes=True)

    album_id: str = Field(description="Spotify's album id — the record's own key")
    album_uri: str | None = Field(
        default=None, description="The stored ``spotify:album:<id>`` URI"
    )
    spotify_url: str | None = Field(
        default=None, description="The album's page on Spotify, when its id is real"
    )
    name: str = Field(description="Album or single name, as Spotify returned it")
    artist_id: int = Field(
        description="``artists.id`` of the *followed* artist the release is filed under"
    )
    artist_name: str = Field(default="", description="That artist's name")
    album_type: str = Field(
        default="", description="``album`` or ``single`` — Spotify's own word"
    )
    release_date: str = Field(
        default="", description="The raw date string, exactly as Spotify returned it"
    )
    release_date_precision: str = Field(
        default="", description="``day``, ``month`` or ``year`` — what the date means"
    )
    released_on: datetime.date | None = Field(
        default=None,
        description="The stored date, padded by the ingest; ``None`` is outside every window",
    )
    total_tracks: int = Field(default=0, ge=0, description="Spotify's track count")
    held_tracks: int = Field(
        default=0, ge=0, description="Tracks of this album our catalogue already holds"
    )
    already_held: bool = Field(
        default=False, description="``held_tracks > 0`` — the dedup, on the row"
    )
    score: float = Field(default=0.0, description="The match score, 0–100, one decimal")
    artist_signal: float = Field(
        default=0.0, ge=0, le=1, description="The artist term, normalised 0–1"
    )
    genre_signal: float = Field(
        default=0.0, ge=0, le=1, description="The genre term, normalised 0–1"
    )
    artist_rank: int | None = Field(
        default=None, description="Where the artist sits in ``artist_affinity``"
    )
    artist_plays: int | None = Field(
        default=None, description="That artist's plays in the profile"
    )
    artist_score: float | None = Field(
        default=None, description="That artist's raw affinity score"
    )
    matched_genre: str | None = Field(
        default=None, description="The genre the genre term came from, if any"
    )
    why: str = Field(description="Why this row is here, as its own numbers")


class ReleaseIngest(BaseModel):
    """The releases category's recorded state — when it last worked, and how late.

    Read from the category's own ``sync_state`` row, the one the ingest writes:
    ``stale`` is the rail's rule (``services/ingest_health.assess``) applied to
    that recorded timestamp, so the banner this surface renders is an assertion
    about a stored fact rather than a decoration.  The counts beside it are what
    the run stored, which is how an empty list distinguishes "never ran" from
    "ran and found nothing".
    """

    model_config = ConfigDict(from_attributes=True)

    source: str = Field(description="The ``sync_state.source`` this was read from")
    label: str = Field(description="The category's name — ``Releases``")
    interval_seconds: int = Field(
        ge=1, description="How often the rail runs it, in seconds"
    )
    interval_label: str = Field(description="That interval in words: ``every 6 h``")
    last_success_at: datetime.datetime | None = Field(
        default=None, description="The last run that worked (``success``/``partial``)"
    )
    last_attempt_at: datetime.datetime | None = Field(
        default=None, description="The last run of any kind"
    )
    last_status: str | None = Field(
        default=None, description="That run's recorded status"
    )
    last_error: str | None = Field(
        default=None, description="The error string, when the last run failed"
    )
    age_seconds: int | None = Field(
        default=None, description="How long ago the reference run was"
    )
    stale: bool = Field(
        description="Whether the last success is older than the interval, or absent"
    )
    ever_run: bool = Field(description="Whether the category has a recorded run at all")
    last_success_label: str = Field(description="The last success, or ``never``")
    overdue_label: str = Field(
        description="How far past its interval it is: ``3 h overdue``, ``never synced``"
    )
    sentence: str = Field(
        description="The freshness, as the one sentence the page prints"
    )
    stored_releases: int = Field(
        default=0, ge=0, description="Release records the stored payload holds"
    )
    artists_asked: int | None = Field(
        default=None, description="Followed artists the last run asked about"
    )
    fetched: int | None = Field(
        default=None, description="Release records the last run fetched"
    )
    fetched_at: str | None = Field(
        default=None, description="When the payload itself was fetched (ISO-8601)"
    )
    error_count: int = Field(
        default=0, ge=0, description="Per-artist failures the last run recorded"
    )


class NewReleases(BaseModel):
    """The whole answer behind ``/discover/releases``, for one window.

    ``rows == []`` is a state, not a failure, and ``empty_reason`` says which of
    the four absences it is: the rail has never recorded a run, the run stored
    nothing, the stored releases are all outside the window, or every release in
    the window is already ours (the dedup stated as the reason).  A *read* that
    failed is none of those — the page renders its degraded state for that, as
    every B-4 surface does.
    """

    model_config = ConfigDict(from_attributes=True)

    rows: list[ReleaseRow] = Field(
        default_factory=list, description="Scored rows, new first, best first"
    )
    window_days: int = Field(description='What "new" means on this render')
    window_choices: list[int] = Field(
        default_factory=list, description="The windows the surface offers as links"
    )
    window_sentence: str = Field(description="The window, in the surface's own words")
    order_words: str = Field(description="The order the SQL applied, in words")
    dedup_sentence: str = Field(description="How many releases were left out, and why")
    truncation_sentence: str | None = Field(
        default=None, description="Why the list is shorter than the window holds"
    )
    empty_reason: str | None = Field(
        default=None, description="Why there are no rows, when there are none"
    )
    profile_reason: str | None = Field(
        default=None, description="Why no row carries a match score, when none does"
    )
    has_profile: bool = Field(description="Whether a taste profile was read")
    limit: int = Field(ge=1, description="How many rows were asked for")
    stored_count: int = Field(
        default=0, ge=0, description="Distinct albums the rail holds"
    )
    in_window_count: int = Field(
        default=0, ge=0, description="Stored albums released inside the window"
    )
    new_count: int = Field(
        default=0,
        ge=0,
        description="In-window releases we do not hold — the list's true size",
    )
    already_held_count: int = Field(
        default=0, ge=0, description="In-window releases we already hold"
    )
    shown: int = Field(default=0, ge=0, description="Rows actually drawn")
    truncated: bool = Field(description="Whether the limit cut the list short")
    ingest: ReleaseIngest = Field(description="When the rail last filled this list")


class UnknownArtistChoice(BaseModel):
    """One artist the *Discover unknown* picker offers, and how much is unheard (E-5).

    ``unplayed`` is the number of the artist's tracks the owner has never played —
    the size of the list a tap opens — so the picker row can state it before the
    tap rather than letting the reader discover an empty screen.  ``heard`` is the
    complement of it, and both are counts of *tracks*, not plays.
    """

    model_config = ConfigDict(from_attributes=True)

    artist_id: int = Field(description="``artists.id`` — the list's route key")
    name: str = Field(description="Artist name")
    genres: list[str] = Field(
        default_factory=list, description="The artist's genre tags, as stored"
    )
    tracks: int = Field(default=0, ge=0, description="Tracks we hold for the artist")
    albums: int = Field(default=0, ge=0, description="Albums we hold tracks from")
    unplayed: int = Field(
        default=0, ge=0, description="The artist's tracks never played here"
    )
    plays: int = Field(default=0, ge=0, description="The owner's plays of the artist")

    @property
    def heard(self) -> int:
        """How many of the artist's tracks have been played at least once."""
        return max(0, self.tracks - self.unplayed)

    @property
    def unplayed_share(self) -> float:
        """The share of the artist still unknown, in ``0…1`` (0 when no tracks)."""
        if self.tracks <= 0:
            return 0.0
        return self.unplayed / self.tracks


class UnknownTrackRow(BaseModel):
    """One ranked row: a track of an artist's catalogue the owner has never played (E-5).

    ``similarity`` is the statement's own ``1 - (candidate <=> taste)`` — the
    cosine between the track's normalised 12-d feature vector and the
    play-weighted centroid of what the owner has already played.  It is carried,
    not recomputed, so the number the page prints and the number the SQL ordered
    by cannot disagree.  ``why`` is the row's sentence naming it (the same honesty
    E-2's and E-4's rows carry).

    The projection is what :func:`track_actions` (B-6) reads (``name``,
    ``artist_name``, ``track_id``, ``spotify_id``, ``spotify_uri``) plus the
    ranking evidence.  There is no album art and no release year: like E-2's rows,
    this schema has no image URL on any table and ``albums`` has no release date,
    so the row shows the evidence where the reference design shows artwork.
    """

    model_config = ConfigDict(from_attributes=True)

    track_id: int = Field(description="``tracks.id``, for the Open context link")
    name: str = Field(description="Track name")
    artist_name: str = Field(default="", description="Primary artist name")
    artist_id: int = Field(description="``artists.id`` the row was drawn from")
    album_id: int | None = Field(default=None, description="``albums.id``, when known")
    album_name: str | None = Field(default=None, description="Album name, when known")
    spotify_id: str | None = Field(default=None, description="Real Spotify track id")
    spotify_uri: str | None = Field(default=None, description="Stored Spotify URI")
    duration_ms: int | None = Field(default=None, description="Duration, when known")
    similarity: float = Field(
        description="Cosine of the track's 12-d vector to the owner's taste centroid"
    )
    energy: float | None = Field(default=None, description="Stored energy, 0–1")
    valence: float | None = Field(default=None, description="Stored valence, 0–1")
    danceability: float | None = Field(
        default=None, description="Stored danceability, 0–1"
    )
    instrumentalness: float | None = Field(
        default=None, description="Stored instrumentalness, 0–1"
    )
    tempo: float | None = Field(default=None, description="Stored tempo, BPM")
    why: str = Field(description="Why this row is here, in its own numbers")


class UnknownTracks(BaseModel):
    """The whole answer behind ``/discover/unknown/<artist>`` for one artist (E-5).

    ``rows`` are the artist's never-played tracks ranked by feature similarity to
    what the owner already likes — the item's whole point.  ``taste_plays`` is the
    size of the sample the taste vector is the mean of, so the ranking states its
    own evidence; ``unplayed_tracks`` and ``unplayed_with_features`` are the two
    counts that keep "nothing unplayed" and "nothing rankable" apart.

    ``empty_reason`` distinguishes the three absences the surface must not
    confuse: no taste to rank against, the whole catalogue already played, and
    unplayed tracks with no vector to measure.  A *read* that failed is none of
    these and renders the page's degraded state instead.  ``query`` names the SQL
    builder the list was read from, printed on the screen the way C-13's charts
    print theirs.
    """

    model_config = ConfigDict(from_attributes=True)

    artist_id: int = Field(description="``artists.id``")
    artist_name: str = Field(description="Artist name")
    genres: list[str] = Field(default_factory=list, description="The artist's tags")
    spotify_id: str | None = Field(default=None, description="Real Spotify artist id")
    catalogue_tracks: int = Field(default=0, ge=0, description="Tracks we hold")
    catalogue_albums: int = Field(default=0, ge=0, description="Albums we hold")
    played_tracks: int = Field(
        default=0, ge=0, description="Tracks played at least once"
    )
    unplayed_tracks: int = Field(
        default=0, ge=0, description="Tracks never played here"
    )
    unplayed_with_features: int = Field(
        default=0, ge=0, description="Never-played tracks with a usable 12-d vector"
    )
    plays: int = Field(default=0, ge=0, description="The owner's plays of the artist")
    taste_plays: int = Field(
        default=0, ge=0, description="Plays the taste centroid is the mean of"
    )
    rows: list[UnknownTrackRow] = Field(
        default_factory=list, description="Never-played tracks, closest to taste first"
    )
    query: str = Field(default="", description="The SQL builder the list was read from")
    empty_reason: str | None = Field(
        default=None, description="Why the list is empty, when it is"
    )
    limit: int = Field(default=25, ge=1, description="How many tracks were asked for")
