"""Analytics service — orchestration layer over raw SQL queries.

``AnalyticsService`` wraps an async SQLAlchemy session, calls the parameterised
queries defined in :mod:`spotify_ai.db.queries`, and returns Pydantic models.
"""

import asyncio
import logging
import time
from datetime import date, datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.cache import global_query_cache
from spotify_ai.analytics.date_windows import (
    normalize_window_days,
    trailing_window_bounds,
)
from spotify_ai.analytics.platforms import normalize_platform_rows
from spotify_ai.analytics.cursor import (
    InvalidCursor,
    decode_cursor,
    decode_playlist_cursor,
    encode_cursor,
    encode_playlist_cursor,
)
from spotify_ai.analytics.filters import GENRE_OPTION_LIMIT, TrackFilters
from spotify_ai.analytics.telemetry import global_telemetry
from spotify_ai.core.relative_time import relative_time
from spotify_ai.services import ingest_health
from spotify_ai.services import releases as releases_surface
from spotify_ai.services.period import resolve_period
from spotify_ai.services.create_similar import (
    EMPTY_POOL_REASON,
    EMPTY_SOURCE_REASON,
    HANDED_NOTE,
    NO_PROFILE_NOTE,
    SOURCE_PLAYLIST,
    SOURCE_SEED,
    SOURCE_TRACK_LIMIT,
    TASTE_WEIGHT,
    CreateSimilarRequest,
    centroid,
    has_direction,
    parse_vector,
    rank_rows,
    source_subject,
    vector_text,
)
from spotify_ai.services.taste_engine import TasteEngine
from spotify_ai.services.genre_explore import (
    DEFAULT_GENRE_LIMIT,
    DEFAULT_PLAYLIST_SIZE,
    GENRE_QUERY_NAME,
    PLAYLIST_QUERY_NAME,
    affine_artists,
    build_playlist,
    candidates_from_rows,
    missing_genre_reason,
    no_genres_reason,
    playlist_size,
)
from spotify_ai.services.similar_songs import (
    DEFAULT_LIMIT,
    DEFAULT_MOOD,
    MAX_LIMIT,
    explain,
    mood_evidence,
    mood_filter,
)
from spotify_ai.services.mood_dj import (
    DjCandidate,
    DjSession,
    build_stream,
    length_value,
    load_mood,
    no_rows_reason,
    parse_skipped,
)
from spotify_ai.services.unknown import (
    DEFAULT_ARTIST_LIMIT,
    TasteCentroid,
    UnknownRow,
    artist_limit_value,
    empty_reason,
    limit_value,
    ranking_sentence,
)
from spotify_ai.analytics.streak import (
    YEAR_DAYS,
    build_calendar,
    compute_streaks,
    local_today,
    streak_sentence,
)
from spotify_ai.analytics.provenance import (
    DailyTrendSeries,
    build_daily_series,
)
from spotify_ai.analytics.year_review import (
    empty_sentence,
    headline_sentence,
    is_promised,
    months as year_months,
    offered_years,
    requested_year,
    # Aliased: this module defines its own ``window_label(start, end)`` for the
    # time machine (C-11), which would shadow this year-shaped one and be called
    # with a single ``int``.  The two are different functions with one name.
    window_label as year_window_label,
)
from spotify_ai.analytics.schemas import (
    AnniversaryYear,
    ArtistContext,
    CreateSimilarPlan,
    CreateSimilarRow,
    CreateSimilarSource,
    DailyTrend,
    DashboardSummary,
    DayOfWeekBreakdown,
    Discography,
    DiscographyAlbum,
    DiscographyArtistChoice,
    GenreAffinityArtist,
    GenreExclusion,
    GenreExplore,
    GenrePlayCount,
    GenrePlaylistTrack,
    DiscographyCoverage,
    DiscographyPlaylist,
    DiscographyPlaylistEntry,
    DiscographyTrackRow,
    GenreDistribution,
    HistoryExportRow,
    HourlyPattern,
    InsightsSummary,
    LibraryCounts,
    LibraryGrid,
    LibraryPlaylist,
    ListeningClock,
    ListeningStats,
    ListeningStreak,
    MonthlyTrend,
    MoodMap,
    MoodDjPick,
    MoodDjStream,
    MoodPoint,
    MoodQuadrant,
    NewReleases,
    PeriodRange,
    PlatformDeviceItem,
    PlatformFamilyItem,
    PlatformUsageItem,
    PlaybackHistoryPage,
    PlaybackHistoryRow,
    PlaylistArtistShare,
    PlaylistConcentration,
    PlaylistDetail,
    PlaylistFeatureAverages,
    PlaylistInsights,
    PlaylistMoodShare,
    PlaylistNeglectedTrack,
    YearInReview,
    YearReviewMonth,
    YearReviewYear,
    PlaylistPlayCoverage,
    PlaylistTempoShare,
    PlaylistTrackPlay,
    PlaylistTrackRow,
    RediscoveryTrack,
    ReleaseIngest,
    ReleaseRow,
    RADAR_AXIS_LABELS,
    RadarAxis,
    SearchResult,
    SeedPick,
    SeedPicks,
    SimilarSeedTrack,
    SimilarSongs,
    SimilarTrack,
    SoundRadar,
    StatsHome,
    StreakCalendar,
    StreakCalendarDay,
    TempoBreakdown,
    TempoBucketItem,
    TimeMachine,
    TopArtistResponse,
    TopTrackResponse,
    TotalStats,
    TrackContext,
    TrackFeatureSet,
    TrackMemory,
    UnknownArtistChoice,
    UnknownTrackRow,
    UnknownTracks,
    VibeCoverage,
)
from spotify_ai.playlist_studio.edits import EditRequest, EditTrack, PlaylistSource
from spotify_ai.playlist_studio.preview import assemble
from spotify_ai.playlist_studio.schemas import StudioPreview
from spotify_ai.db.queries import (
    ALBUM_RELEASE_DATE_AVAILABLE,
    ANNIVERSARY_PLAYS_PER_YEAR,
    ARTIST_CONTEXT_TRACK_LIMIT,
    DISCOGRAPHY_ARTIST_LIMIT_DEFAULT,
    DISCOGRAPHY_ARTIST_LIMIT_MAX,
    DISCOGRAPHY_TRACKS_LIMIT_DEFAULT,
    DISCOGRAPHY_TRACKS_LIMIT_MAX,
    MOOD_QUADRANTS,
    PLAYBACK_HISTORY_LIMIT_DEFAULT,
    PLAYBACK_HISTORY_LIMIT_MAX,
    PLAYLIST_INSIGHTS_LIMIT_DEFAULT,
    PLAYLIST_INSIGHTS_LIMIT_MAX,
    PLAYLIST_TRACKS_LIMIT_DEFAULT,
    PLAYLIST_TRACKS_LIMIT_MAX,
    LIKED_TRACKS_LIMIT_DEFAULT,
    REDISCOVERY_LIMIT_DEFAULT,
    get_year_review_index,
    get_year_review_months,
    get_year_review_top_artists,
    get_year_review_top_genres,
    get_year_review_top_tracks,
    liked_tracks as liked_tracks_query,
    get_year_review_totals,
    REDISCOVERY_LIMIT_MAX,
    REDISCOVERY_YEARS_DEFAULT,
    SEED_PICK_LIMIT,
    RADAR_AXES,
    RADAR_CURRENT,
    RADAR_PREVIOUS,
    TEMPO_EDGES,
    TIME_MACHINE_WINDOW_DEFAULT,
    TIME_MACHINE_WINDOW_MAX,
    TRACK_CONTEXT_HISTORY_LIMIT,
    TRACK_CONTEXT_MEMORY_LIMIT,
    create_similar_candidates,
    create_similar_source_tracks,
    discography_artists,
    discography_header,
    discography_order_keys,
    discography_tracks,
    get_anniversary_plays,
    get_anniversary_windows,
    get_artist_header,
    get_artist_top_tracks,
    get_artist_window,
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
    get_mood_map,
    get_mood_map_excluded,
    get_monthly_trend,
    get_overall_skip_rate,
    get_platform_breakdown,
    get_recent_plays,
    get_rediscovery_queue,
    get_related_memories,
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
    get_track_audio_features,
    get_track_header,
    get_track_play_history,
    get_unique_counts_range,
    genre_tags,
    library_counts,
    library_grid,
    playlist_artist_concentration,
    most_played_seed_tracks,
    mood_dj_pool,
    mood_dj_skipped_artists,
    new_releases_for_followed_artists,
    new_releases_order_words,
    new_releases_state,
    playlist_edit_rows,
    playlist_edit_source,
    playlist_feature_averages,
    playlist_filtered_track_count,
    playlist_header,
    playlist_mood_distribution,
    playlist_never_played,
    playlist_play_coverage,
    playlist_tempo_distribution,
    playlist_track_plays,
    playlist_tracks_page,
    search_catalog,
    similar_seed,
    similar_tracks,
    vibe_vector_coverage,
    # ── E-4 · Explore genres ──────────────────────────────────────────────
    GENRE_MIN_PLAYS_DEFAULT,
    genre_affinity_artists,
    genre_play_counts,
    genre_playlist_candidates,
    genreless_played_artists,
    # ── E-5 · Discover unknown ────────────────────────────────────────────
    UNKNOWN_QUERY_NAME,
    taste_centroid,
    unknown_artist_header,
    unknown_artist_tracks,
    unknown_artists,
)

log = logging.getLogger(__name__)


_SPOTIFY_TRACK_PREFIX = "spotify:track:"


def _artist_genres(raw: str | None) -> list[str]:
    """The artist's genre tags, de-duplicated and alphabetical.

    ``get_artist_header`` hands back the tags as one comma-separated string
    (``string_agg`` in the artist's own ``genres``-ordered query); the payload
    carries them as a list.  Sorting and de-duplicating here keeps one artist's
    badges in the same order on every request even where the JSONB array holds a
    repeated tag.
    """
    if not raw:
        return []
    return sorted({tag.strip() for tag in raw.split(",") if tag.strip()})


def spotify_track_id(uri: str | None) -> str | None:
    """The real Spotify track id inside *uri*, or ``None`` when it has none.

    Imported history identifies some tracks with synthetic ids that no Spotify
    endpoint accepts, and a response is free to carry a whole ``open.spotify.com``
    URL instead of a URI.  Only a genuine Spotify identity is returned, so a row
    without one keeps the row's documented search fallback (KI-027) instead of
    linking a track page that does not exist.
    """
    if not uri:
        return None
    candidate = uri.strip()
    if candidate.startswith(_SPOTIFY_TRACK_PREFIX):
        return candidate[len(_SPOTIFY_TRACK_PREFIX) :] or None
    if "/track/" in candidate:
        return candidate.rsplit("/track/", 1)[-1].split("?")[0] or None
    if candidate.isalnum() and len(candidate) == 22:
        return candidate
    return None


def search_entity_id(uri: str | None) -> str | None:
    """The real Spotify id inside *uri*, for **any** search-hit kind (E-9).

    The one search field returns artists, tracks, albums and playlists, whose
    ``spotify_uri`` follows the same three shapes ``spotify_track_id`` handles
    for tracks: ``spotify:<kind>:<id>``, an ``open.spotify.com`` URL, or a bare
    id.  The dataset also carries synthetic ``local:<kind>:<hex>`` URIs for
    imported rows (KI-027) and ``user_playlists.spotify_id`` is nullable, so a
    row with no genuine identity returns ``None`` and the surface falls back to
    Spotify's search URL instead of linking a page that does not exist.
    """
    if not uri:
        return None
    candidate = uri.strip()
    if candidate.startswith("spotify:"):
        parts = candidate.split(":")
        tail = parts[-1] if len(parts) == 3 else ""
        return tail or None
    if "/" in candidate:
        return candidate.rsplit("/", 1)[-1].split("?")[0] or None
    if candidate.isalnum() and len(candidate) == 22:
        return candidate
    return None


def spotify_playlist_url(uri: str | None) -> str | None:
    """The playlist's own page on Spotify, or ``None`` when it has no real id (D-1).

    ``user_playlists.spotify_id`` is 948 genuine ``spotify:playlist:<id>`` URIs
    and 791 synthetic ``local:playlist:<hex>`` ones (KI-027), so the card's link
    goes through :func:`search_entity_id` — the rule E-9 already established for
    "is this row's id real" — rather than a second reading of the same column.
    A synthetic id links nowhere instead of linking a page that does not exist.
    """
    entity = search_entity_id(uri)
    return f"https://open.spotify.com/playlist/{entity}" if entity else None


def spotify_album_url(uri: str | None) -> str | None:
    """The album's own page on Spotify, or ``None`` when its id is not real.

    E-6's stored records come from Spotify's own ``/artists/{id}/albums`` answer,
    so their ids are genuine and the link is the row's one external action.  The
    reading is :func:`search_entity_id`'s — the same rule
    :func:`spotify_playlist_url` and the discography's album link follow — so a
    record whose id a future ingest wrote differently links nowhere rather than
    to a page that does not exist.
    """
    entity = search_entity_id(uri)
    return f"https://open.spotify.com/album/{entity}" if entity else None


def _optional_int(value: object) -> int | None:
    """*value* as an int, or ``None`` when it is missing.

    The releases state row's counts (``artists``/``fetched``) are absent for a
    category that has never run, and ``0`` would be a different claim from "the
    run did not record this" — so the two are kept apart.
    """
    return None if value is None else int(value)


def _display_timezone() -> str:
    """The configured display timezone (C-7), or ``"UTC"`` when unreadable.

    Every timezone-aware surface reads the setting through this one helper, so
    the streak calendar's local day edge and the listening clock's local hour
    bins can never be decided in two different zones.  A settings object that
    cannot be constructed (a broken environment variable, no config file) is not
    a reason to fail a page: UTC is the honest default and is what the setting
    itself defaults to.
    """
    try:
        from spotify_ai.config.settings import Settings

        return Settings().display_timezone or "UTC"
    except Exception:  # noqa: BLE001
        return "UTC"


# ---------------------------------------------------------------------------
# C-11 · the anniversary window, decided once
# ---------------------------------------------------------------------------


def _anniversary_date(year: int, month: int, day: int) -> date:
    """*day* of *month* in *year*, clamped to that month's own length.

    Mirrors the ``LEAST(...)`` clamp in
    :func:`spotify_ai.db.queries.get_anniversary_windows`: a 29 February anchor
    is a real date in a leap year and an *error* in every other one, so the
    common years read it as the 28th.  One rule, in both languages, so the
    window the page states is the window the query counted.
    """
    try:
        return date(year, month, day)
    except ValueError:
        return date(year, month, day - 1)


def anniversary_window(anchor: date, window_days: int) -> tuple[date, date]:
    """The inclusive ``(start, end)`` window *window_days* either side of *anchor*.

    "On/around that date" is this pair and nothing else.  It is public because
    the page builds its degraded placeholder with the same arithmetic — one
    function decides what the window means, so a failed read cannot render a
    different week from a successful one.
    """
    span = max(0, int(window_days))
    own = _anniversary_date(anchor.year, anchor.month, anchor.day)
    return own - timedelta(days=span), own + timedelta(days=span)


def window_label(start: date, end: date) -> str:
    """The window in words — ``"25 Sep – 1 Oct"``, the phrase both halves state."""
    return f"{start.day} {start.strftime('%b')} – {end.day} {end.strftime('%b')}"


def _years_before(value: date, years: int) -> date:
    """*value* shifted back *years*, clamping 29 February to the 28th.

    The rediscovery cutoff, in the same shape as the anniversary clamp: a
    threshold computed on the wrong day would put a track on or off the queue
    for being one day older than it is.
    """
    try:
        return value.replace(year=value.year - years)
    except ValueError:
        return value.replace(year=value.year - years, day=28)


def _years_between(earlier: date, later: date) -> int:
    """Whole years from *earlier* to *later*; ``0`` when *later* is not after it."""
    years = later.year - earlier.year
    if (later.month, later.day) < (earlier.month, earlier.day):
        years -= 1
    return max(0, years)


class AnalyticsService:
    """Read-only analytics queries against the Spotify listening data.

    Usage::

        service = AnalyticsService(session)
        top = await service.top_artists(period_days=30, limit=20)
    """

    def __init__(
        self,
        session: AsyncSession,
        data_anchor_date: date | None = None,
    ) -> None:
        if not isinstance(session, AsyncSession):
            msg = f"Expected AsyncSession, got {type(session).__name__}"
            raise TypeError(msg)
        self._session = session
        self._data_anchor_date = data_anchor_date

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _coerce_float(val: Any) -> float:
        """Convert a database value to float, handling ``None`` and ``Decimal``."""
        if val is None:
            return 0.0
        if isinstance(val, Decimal):
            return float(val)
        return float(val)

    @staticmethod
    def _coerce_int(val: Any) -> int:
        """Convert a database value to int, handling ``None``."""
        return int(val) if val is not None else 0

    @staticmethod
    def _named_window(stmt: Any) -> int:
        """The window *stmt* names in its own SQL — read off the query itself.

        C-2: the three period-aware leaderboards select ``:period_days AS
        period_days``, so the payload's window is taken from the query that
        produced the numbers rather than echoed back from the caller.  A "7d"
        label therefore cannot sit over a 30-day count.
        """
        return int(stmt.compile().params["period_days"])

    def _cache_key(self, method: str, **params: Any) -> str:
        """Build a deterministic cache key for an analytics query.

        Includes the method name, all bound parameters, and the optional
        data anchor date so that caches are automatically invalidated
        when the anchor shifts.
        """
        parts = [method]
        for k, v in sorted(params.items()):
            parts.append(f"{k}={v}")
        if self._data_anchor_date is not None:
            parts.append(f"anchor={self._data_anchor_date.isoformat()}")
        return ":".join(parts)

    async def _fetch_all(
        self, stmt, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """Execute a statement and return rows as dicts (list may be empty)."""
        t0 = time.monotonic()
        result = await self._session.execute(stmt, params or {})
        duration_ms = (time.monotonic() - t0) * 1000
        global_telemetry.record_db_query(duration_ms=duration_ms)
        rows = result.fetchall()
        if not rows:
            return []
        keys = result.keys()
        return [dict(zip(keys, row, strict=False)) for row in rows]

    async def _fetch_one(
        self, stmt, params: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """Execute a statement and return a single row as dict, or ``None``."""
        t0 = time.monotonic()
        result = await self._session.execute(stmt, params or {})
        duration_ms = (time.monotonic() - t0) * 1000
        global_telemetry.record_db_query(duration_ms=duration_ms)
        row = result.one_or_none()
        if row is None:
            return None
        return dict(zip(result.keys(), row, strict=False))

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def top_artists(
        self, period_days: int = 30, limit: int = 20
    ) -> list[TopArtistResponse]:
        """Return the most-played artists over the trailing *period_days*.

        Results are cached for 300 seconds (configurable via
        ``global_query_cache``).
        """
        key = self._cache_key("top_artists", period_days=period_days, limit=limit)
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        stmt = get_top_artists(period_days=period_days, limit=limit)
        params: dict[str, object] = {}
        if self._data_anchor_date is not None:
            params["data_anchor"] = self._data_anchor_date
        rows = await self._fetch_all(stmt, params or None)
        results = [
            TopArtistResponse(
                name=r["name"],
                plays=self._coerce_int(r["plays"]),
                hours=round(self._coerce_float(r["hours"]), 2),
                genre_hint=r.get("genre_hint"),
                artist_id=(
                    self._coerce_int(r["artist_id"])
                    if r.get("artist_id") is not None
                    else None
                ),
            )
            for r in rows
        ]
        # S2 · the ``artists`` table can hold two rows with the same name (one per
        # ingest source), and the query joins plays through whichever id it hit, so
        # a leaderboard could show ``Thrice`` at #2 and #8.  One artist is one row:
        # rows whose ``name.strip().casefold()`` match are merged — plays and hours
        # summed, the id of the busiest row kept (that is the row a listener would
        # open), the first non-null genre hint kept — and the ranking is re-sorted
        # and re-sliced *after* the merge, so the limit counts distinct artists.
        merged: dict[str, TopArtistResponse] = {}
        for item in results:
            name_key = item.name.strip().casefold()
            existing = merged.get(name_key)
            if existing is None:
                merged[name_key] = item
                continue
            busiest = existing if existing.plays >= item.plays else item
            merged[name_key] = TopArtistResponse(
                name=busiest.name,
                plays=existing.plays + item.plays,
                hours=round(existing.hours + item.hours, 2),
                genre_hint=existing.genre_hint or item.genre_hint,
                artist_id=busiest.artist_id,
            )
        results = sorted(merged.values(), key=lambda a: a.plays, reverse=True)[:limit]
        global_query_cache.set(key, results)
        return results

    async def artist_context(
        self,
        artist_id: int,
        period_days: int = 30,
        track_limit: int = ARTIST_CONTEXT_TRACK_LIMIT,
    ) -> ArtistContext | None:
        """C-6 · one artist in our own terms — the page a leaderboard row opens.

        ``None`` means "there is no such artist" and only that: the page answers
        404 for it.  An artist nobody has played still returns an
        ``ArtistContext`` (``total_plays`` 0, an empty window) — "we have never
        played this artist" and "there is no such artist" are different answers
        and the page says which one it is.

        The window is read off the query that produced the numbers
        (``:period_days AS period_days``), the rule ``stats_home`` and
        ``mood_map`` already follow, so the heading cannot state a window the
        numbers were not counted over.  ``period_label`` comes from the period
        table rather than being re-derived here.
        """
        key = self._cache_key(
            "artist_context",
            artist_id=artist_id,
            period_days=period_days,
            limit=track_limit,
        )
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        header = await self._fetch_one(get_artist_header(artist_id))
        if header is None:
            return None

        window_stmt = get_artist_window(artist_id, period_days=period_days)
        named_window = self._named_window(window_stmt)
        params: dict[str, object] = {}
        if self._data_anchor_date is not None:
            params["data_anchor"] = self._data_anchor_date

        window = await self._fetch_one(window_stmt, params or None)
        track_rows = await self._fetch_all(
            get_artist_top_tracks(
                artist_id, period_days=named_window, limit=track_limit
            ),
            params or None,
        )

        name = header["name"]
        context = ArtistContext(
            artist_id=self._coerce_int(header["artist_id"]),
            name=name,
            genres=_artist_genres(header.get("genres")),
            # A local ``local:artist:…`` URI is not a Spotify identity; only a
            # resolved ``spotify_id`` (or a genuine URI) may build the link.
            spotify_id=header.get("spotify_id")
            or spotify_track_id(header.get("spotify_uri")),
            total_plays=self._coerce_int(header["total_plays"]),
            first_played_at=header.get("first_played_at"),
            last_played_at=header.get("last_played_at"),
            period_days=named_window,
            period_label=resolve_period(named_window).label,
            period_plays=self._coerce_int(window["plays"]) if window else 0,
            period_hours=round(self._coerce_float(window["hours"]), 2)
            if window
            else 0.0,
            period_tracks=self._coerce_int(window["tracks"]) if window else 0,
            top_tracks=[
                TopTrackResponse(
                    name=r["name"],
                    artist_name=name,
                    plays=self._coerce_int(r["plays"]),
                    hours=round(self._coerce_float(r["hours"]), 2),
                    track_id=self._coerce_int(r["track_id"]),
                    spotify_id=spotify_track_id(r.get("spotify_uri")),
                    spotify_uri=r.get("spotify_uri"),
                )
                for r in track_rows
            ],
        )
        global_query_cache.set(key, context)
        return context

    async def top_tracks(
        self, period_days: int = 30, limit: int = 20
    ) -> list[TopTrackResponse]:
        """Return the most-played tracks over the trailing *period_days*.

        Results are cached for 300 seconds (configurable via
        ``global_query_cache``).
        """
        key = self._cache_key("top_tracks", period_days=period_days, limit=limit)
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        stmt = get_top_tracks(period_days=period_days, limit=limit)
        params: dict[str, object] = {}
        if self._data_anchor_date is not None:
            params["data_anchor"] = self._data_anchor_date
        rows = await self._fetch_all(stmt, params or None)
        results = [
            TopTrackResponse(
                name=r["name"],
                artist_name=r["artist_name"],
                plays=self._coerce_int(r["plays"]),
                hours=round(self._coerce_float(r["hours"]), 2),
                # KI-027: the row's Spotify action is the official track URL when
                # the track has a real id, and the search fallback when it has
                # none (synthetic local URI) — never a deep link to nothing.
                spotify_id=spotify_track_id(r.get("spotify_uri")),
                spotify_uri=r.get("spotify_uri"),
            )
            for r in rows
        ]
        # S2 · the same recording can exist as two catalogue rows (one per ingest
        # source), so an all-time leaderboard drew "Glass Houses" twice and
        # pushed a genuine eighth track off the list.  Merge rows whose title and
        # artist match case-insensitively — plays and hours summed, the first
        # playable id kept, re-sorted and re-sliced after the merge so the limit
        # counts distinct recordings.  The dashboard's own partial deduplicated
        # for display; this fixes it for every surface, including /insights.
        merged_tracks: dict[tuple[str, str], TopTrackResponse] = {}
        for item in results:
            tkey = (
                item.name.strip().casefold(),
                (item.artist_name or "").strip().casefold(),
            )
            kept = merged_tracks.get(tkey)
            if kept is None:
                merged_tracks[tkey] = item
                continue
            merged_tracks[tkey] = TopTrackResponse(
                name=kept.name,
                artist_name=kept.artist_name,
                plays=kept.plays + item.plays,
                hours=round(kept.hours + item.hours, 2),
                spotify_id=kept.spotify_id or item.spotify_id,
                spotify_uri=kept.spotify_uri or item.spotify_uri,
            )
        results = sorted(
            merged_tracks.values(), key=lambda t: (-t.plays, -t.hours, t.name)
        )[:limit]
        global_query_cache.set(key, results)
        return results

    async def listening_stats(
        self, from_date: str | date, to_date: str | date
    ) -> ListeningStats:
        """Return aggregated plays, hours, and uniqueness for a date range.

        Parameters
        ----------
        from_date, to_date:
            ISO-format date strings (``"2024-01-01"``) or ``datetime.date`` objects.

        Results are cached for 300 seconds (configurable via
        ``global_query_cache``).  The cache key includes both dates so that
        repeated queries for the same range are served from cache.
        """
        fd = from_date if isinstance(from_date, date) else date.fromisoformat(from_date)
        td = to_date if isinstance(to_date, date) else date.fromisoformat(to_date)

        key = self._cache_key(
            "listening_stats", from_date=fd.isoformat(), to_date=td.isoformat()
        )
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        # Daily totals
        daily_rows = await self._fetch_all(
            get_listening_stats_daily(),
            {"from_date": fd, "to_date": td},
        )
        total_plays = sum(self._coerce_int(r["total_plays"]) for r in daily_rows)
        total_hours = sum(self._coerce_float(r["total_hours"]) for r in daily_rows)

        # Unique counts (also carries live listening_history fallback totals)
        unique_row = await self._fetch_one(
            get_unique_counts_range(),
            {"from_date": fd, "to_date": td},
        )
        if unique_row is not None:
            fallback_plays = self._coerce_int(unique_row.get("fallback_plays", 0))
            fallback_hours = self._coerce_float(unique_row.get("fallback_hours", 0.0))
            if fallback_plays > total_plays:
                total_plays = fallback_plays
                total_hours = fallback_hours

        result = ListeningStats(
            total_plays=total_plays,
            total_hours=round(total_hours, 2),
            unique_artists=self._coerce_int(
                unique_row["unique_artists"] if unique_row else 0
            ),
            unique_tracks=self._coerce_int(
                unique_row["unique_tracks"] if unique_row else 0
            ),
            period=PeriodRange(from_date=fd, to_date=td),
        )
        global_query_cache.set(key, result)
        return result

    async def genre_distribution(
        self, period_days: int = 30
    ) -> list[GenreDistribution]:
        """Return play counts broken down by genre tag.

        Percentages are computed relative to the total plays in the period.

        Results are cached for 300 seconds (configurable via
        ``global_query_cache``).
        """
        key = self._cache_key("genre_distribution", period_days=period_days)
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        stmt = get_genre_distribution(period_days=period_days)
        params: dict[str, object] = {}
        if self._data_anchor_date is not None:
            params["data_anchor"] = self._data_anchor_date
        rows = await self._fetch_all(stmt, params or None)
        total = sum(self._coerce_int(r["plays"]) for r in rows) or 1
        results = [
            GenreDistribution(
                genre=r["genre"],
                plays=self._coerce_int(r["plays"]),
                percentage=round(self._coerce_int(r["plays"]) / total * 100, 1),
            )
            for r in rows
        ]
        global_query_cache.set(key, results)
        return results

    async def stats_home(self, period_days: int = 30, limit: int = 10) -> StatsHome:
        """C-2 · the three collapsible leaderboards for one named window.

        One window, one payload.  ``period_days`` is the resolved value from the
        centralised period table (the page resolves it; this layer never
        re-derives it), and every list is produced by a query that named that
        same window in its own SQL — so a "7d" heading can never sit over a
        number counted over 30 days.

        The three lists come from the cached public methods, so a page that asks
        for the stats home and a widget that asks for one list share a cache
        entry instead of paying for the same aggregate twice.  ``limit`` bounds
        the two leaderboards; the genre query applies its own bound.
        """
        key = self._cache_key("stats_home", period_days=period_days, limit=limit)
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        # The window is read off the query that produces the numbers, not echoed
        # back from the caller, and every list below names that same window.
        named_window = self._named_window(
            get_top_artists(period_days=period_days, limit=limit)
        )
        home = StatsHome(
            period_days=named_window,
            period_label=resolve_period(named_window).label,
            top_artists=await self.top_artists(period_days=period_days, limit=limit),
            top_tracks=await self.top_tracks(period_days=period_days, limit=limit),
            top_genres=await self.genre_distribution(period_days=period_days),
        )
        global_query_cache.set(key, home)
        return home

    async def mood_map(self, period_days: int = 30) -> MoodMap:
        """C-3 · every feature-bearing track of the window, energy × valence.

        One window, one payload, following :meth:`stats_home`: the window is read
        off the query that produces the numbers (``:period_days AS period_days``)
        rather than echoed back from the caller, so a "7d" heading can never sit
        over a 30-day point cloud.

        The quadrant counts are the SQL's own (``quadrant_count`` on the rows),
        not recounted here, and the plotted points are exactly the rows that
        query returned — so ``sum(quadrant counts) == len(points) ==
        mapped_tracks`` cannot drift.  The period's played tracks the map cannot
        place are counted by a second query and reported as ``excluded_tracks``:
        a track with no feature row (or an incomplete one) has no mood and is
        shown as an excluded figure, never folded into a quadrant.

        The window is the only cache key component that varies with the period;
        the data anchor is part of the key too, so a shifted anchor does not
        serve a stale map.
        """
        key = self._cache_key("mood_map", period_days=period_days)
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        points_stmt = get_mood_map(period_days=period_days)
        named_window = self._named_window(points_stmt)
        params: dict[str, object] = {}
        if self._data_anchor_date is not None:
            params["data_anchor"] = self._data_anchor_date

        rows = await self._fetch_all(points_stmt, params or None)
        excluded_row = await self._fetch_one(
            get_mood_map_excluded(period_days=period_days), params or None
        )

        points = [
            MoodPoint(
                track_id=self._coerce_int(r["track_id"]),
                name=r["name"],
                artist_name=r["artist_name"],
                energy=self._coerce_float(r["energy"]),
                valence=self._coerce_float(r["valence"]),
                plays=self._coerce_int(r["plays"]),
                quadrant=r["quadrant"],
            )
            for r in rows
        ]

        # The counts come off the rows the SQL counted them on.  Every row of a
        # quadrant carries that quadrant's count, so one row answers for all.
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["quadrant"]] = self._coerce_int(r["quadrant_count"])
        mapped_tracks = self._coerce_int(rows[0]["mapped_tracks"]) if rows else 0

        excluded_tracks = (
            self._coerce_int(excluded_row["excluded_tracks"]) if excluded_row else 0
        )
        played_tracks = (
            self._coerce_int(excluded_row["played_tracks"]) if excluded_row else 0
        )

        mood = MoodMap(
            period_days=named_window,
            period_label=resolve_period(named_window).label,
            points=points,
            quadrants=[
                MoodQuadrant(
                    name=name,
                    count=counts.get(name, 0),
                    share=round(counts.get(name, 0) / mapped_tracks, 4)
                    if mapped_tracks
                    else 0.0,
                )
                for name in MOOD_QUADRANTS
            ],
            mapped_tracks=mapped_tracks,
            excluded_tracks=excluded_tracks,
            played_tracks=played_tracks,
        )
        global_query_cache.set(key, mood)
        return mood

    async def tempo_breakdown(self, period_days: int = 30) -> TempoBreakdown:
        """C-8 · Tempo breakdown into 4 BPM buckets with explicit denominator.

        Buckets: Slow (<90), Medium (90-120), Upbeat (120-150), Fast (>150).
        Counts sum to the period's feature-bearing tracks. Missing/zero tempo tracks
        are reported as excluded_tracks rather than silently discarded or defaulted.
        """
        key = self._cache_key("tempo_breakdown", period_days=period_days)
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        params: dict[str, object] = {"period_days": period_days}
        if self._data_anchor_date is not None:
            params["data_anchor"] = self._data_anchor_date

        rows = await self._fetch_all(
            get_tempo_breakdown(period_days=period_days), params
        )
        ex_row = await self._fetch_one(
            get_tempo_breakdown_excluded(period_days=period_days), params
        )

        mapped_tracks = int(rows[0]["mapped_tracks"]) if rows else 0
        total_plays = int(rows[0]["total_plays"]) if rows else 0
        played_tracks = int(ex_row["played_tracks"]) if ex_row else 0
        excluded_tracks = int(ex_row["excluded_tracks"]) if ex_row else 0

        row_map = {r["bucket"]: r for r in rows}
        bucket_items: list[TempoBucketItem] = []
        for name, label, _, _ in TEMPO_EDGES:
            item = row_map.get(name)
            t_count = int(item["track_count"]) if item else 0
            p_count = int(item["play_count"]) if item else 0
            pct = (
                round((t_count / mapped_tracks * 100), 1) if mapped_tracks > 0 else 0.0
            )
            bucket_items.append(
                TempoBucketItem(
                    bucket=name,
                    label=label,
                    track_count=t_count,
                    play_count=p_count,
                    percentage=pct,
                )
            )

        period_info = resolve_period(period_days)
        result = TempoBreakdown(
            period_days=period_info.days,
            period_label=period_info.label,
            buckets=bucket_items,
            mapped_tracks=mapped_tracks,
            total_plays=total_plays,
            played_tracks=played_tracks,
            excluded_tracks=excluded_tracks,
        )
        global_query_cache.set(key, result)
        return result

    async def recent_sound_radar(self, period_days: int = 30) -> SoundRadar:
        """C-9 · the period's six mean features, and the previous period ghosted.

        **One query produces both series.**  :func:`get_sound_radar` returns a
        row per window (``current``, ``previous``) from one statement, so the
        ghost cannot be counted over a different set of rows or at a different
        instant than the series it is drawn behind.

        **The previous series is absent, not zeroed.**  When the earlier window
        contributed no usable feature row, the query returns no ``previous`` row,
        every axis's ``previous`` stays ``None`` and ``previous_available`` is
        False — the chart then says there is no earlier period instead of drawing
        a shape at zero.  A payload with no ``axes`` at all is the same
        discipline one level up: the period has no mean to draw, and the surface
        states that rather than plotting a zero polygon.

        The window is read off the query that produced the numbers
        (``:period_days AS period_days``), the rule ``stats_home``, ``mood_map``
        and ``artist_context`` follow, so a "7d" heading cannot sit over a
        30-day shape.
        """
        key = self._cache_key("recent_sound_radar", period_days=period_days)
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        stmt = get_sound_radar(period_days=period_days)
        named_window = self._named_window(stmt)
        params: dict[str, object] = {}
        if self._data_anchor_date is not None:
            params["data_anchor"] = self._data_anchor_date

        rows = await self._fetch_all(stmt, params or None)
        by_series = {r["series"]: r for r in rows}
        current = by_series.get(RADAR_CURRENT)
        previous = by_series.get(RADAR_PREVIOUS)

        current_tracks = (
            self._coerce_int(current["mapped_tracks"]) if current is not None else 0
        )
        previous_tracks = (
            self._coerce_int(previous["mapped_tracks"]) if previous is not None else 0
        )
        played_tracks = (
            self._coerce_int(current["played_tracks"]) if current is not None else 0
        )

        # The polygon only exists when the period has a mean to draw: an axis is
        # in the payload only if the current window has tracks behind it, and a
        # previous value only if the earlier window does too.  Nothing is
        # defaulted to 0.0 on the way through.
        axes: list[RadarAxis] = []
        if current is not None and current_tracks > 0:
            axes = [
                RadarAxis(
                    axis=axis,
                    label=RADAR_AXIS_LABELS[axis],
                    current=round(self._coerce_float(current[axis]), 4),
                    previous=(
                        round(self._coerce_float(previous[axis]), 4)
                        if previous is not None and previous_tracks > 0
                        else None
                    ),
                )
                for axis in RADAR_AXES
            ]

        radar = SoundRadar(
            period_days=named_window,
            period_label=resolve_period(named_window).label,
            axes=axes,
            current_tracks=current_tracks,
            current_plays=(
                self._coerce_int(current["total_plays"]) if current is not None else 0
            ),
            played_tracks=played_tracks,
            excluded_tracks=max(played_tracks - current_tracks, 0),
            previous_tracks=previous_tracks,
            previous_plays=(
                self._coerce_int(previous["total_plays"]) if previous is not None else 0
            ),
        )
        global_query_cache.set(key, radar)
        return radar

    async def hourly_patterns(self) -> list[HourlyPattern]:
        """Return listening volume across all hours of the day.

        Results are cached for 300 seconds (configurable via
        ``global_query_cache``).
        """
        key = self._cache_key("hourly_patterns")
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        stmt = get_hourly_patterns()
        rows = await self._fetch_all(stmt)
        results = [
            HourlyPattern(
                hour=self._coerce_int(r["hour"]),
                plays=self._coerce_int(r["plays"]),
                avg_duration_seconds=round(
                    self._coerce_float(r["avg_duration_seconds"]), 1
                )
                if r.get("avg_duration_seconds") is not None
                else None,
            )
            for r in rows
        ]
        global_query_cache.set(key, results)
        return results

    async def listening_clock(self, tz: str | None = None) -> ListeningClock:
        """C-7 · Hour-of-day histogram with computed peak and configurable timezone.

        Fetches hourly patterns from the materialized view. If an explicit timezone
        name is provided (or configured via ``display_timezone`` in settings), the
        UTC hourly bins are shifted by the timezone offset for the current anchor date.

        The peak hour is computed (the hour slot with the highest play count) and
        a user-facing headline sentence ('You press play most at HH:00') is produced.
        """
        raw_patterns = await self.hourly_patterns()
        from spotify_ai.config.settings import Settings

        effective_tz = tz or Settings().display_timezone
        offset_hours = 0
        if effective_tz and effective_tz.upper() != "UTC":
            try:
                from zoneinfo import ZoneInfo

                target_zone = ZoneInfo(effective_tz)
                ref_dt = self._data_anchor_date or datetime.now(dt_timezone.utc)
                if isinstance(ref_dt, date) and not isinstance(ref_dt, datetime):
                    ref_dt = datetime.combine(
                        ref_dt, datetime.min.time(), tzinfo=dt_timezone.utc
                    )
                offset = target_zone.utcoffset(ref_dt)
                if offset is not None:
                    offset_hours = int(offset.total_seconds() // 3600)
            except Exception:
                effective_tz = "UTC"
                offset_hours = 0
        else:
            effective_tz = "UTC"

        hour_map = {h.hour: h for h in raw_patterns}
        adjusted_patterns: list[HourlyPattern] = []
        for h in range(24):
            utc_hour = (h - offset_hours) % 24
            pat = hour_map.get(utc_hour)
            if pat is not None:
                adjusted_patterns.append(
                    HourlyPattern(
                        hour=h,
                        plays=pat.plays,
                        avg_duration_seconds=pat.avg_duration_seconds,
                    )
                )
            else:
                adjusted_patterns.append(
                    HourlyPattern(hour=h, plays=0, avg_duration_seconds=None)
                )

        if adjusted_patterns:
            peak = max(adjusted_patterns, key=lambda p: p.plays)
            peak_hour = peak.hour
            peak_plays = peak.plays
        else:
            peak_hour = 0
            peak_plays = 0

        headline = f"You press play most at {peak_hour:02d}:00"
        return ListeningClock(
            hours=adjusted_patterns,
            peak_hour=peak_hour,
            peak_plays=peak_plays,
            headline_sentence=headline,
            timezone=effective_tz,
        )

    async def daily_trend(self, days: int = 30) -> list[DailyTrend]:
        """Return daily play counts, hours, and skip rates over the trailing *days*.

        Results are cached for 300 seconds (configurable via
        ``global_query_cache``).
        """
        key = self._cache_key("daily_trend", days=days)
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        params: dict[str, object] = {}
        if self._data_anchor_date is not None:
            params["data_anchor"] = self._data_anchor_date
        stmt = get_daily_trend(days=days)
        rows = await self._fetch_all(stmt, params or None)
        if not rows or (days >= 7 and len(rows) <= 1):
            live_rows = await self._fetch_all(
                get_daily_trend_live(days=days), params or None
            )
            if live_rows and (
                len(live_rows) > len(rows)
                or sum(self._coerce_int(r.get("plays", 0)) for r in live_rows)
                > sum(self._coerce_int(r.get("plays", 0)) for r in rows)
            ):
                rows = live_rows

        # Build a lookup for skip rates by date
        skip_rows = await self._fetch_all(
            get_daily_skip_rate(days=days), params or None
        )
        skip_by_date: dict[date, float | None] = {}
        for sr in skip_rows:
            d = sr["date"]
            if isinstance(d, str):
                d = date.fromisoformat(d)
            elif isinstance(d, datetime):
                d = d.date()
            skip_by_date[d] = (
                round(self._coerce_float(sr["skip_rate"]), 4)
                if sr.get("skip_rate") is not None
                else None
            )

        results: list[DailyTrend] = []
        for r in rows:
            d = r["date"]
            if isinstance(d, str):
                d = date.fromisoformat(d)
            elif isinstance(d, datetime):
                d = d.date()
            results.append(
                DailyTrend(
                    date=d,
                    plays=self._coerce_int(r["plays"]),
                    hours=round(self._coerce_float(r["hours"]), 2),
                    skip_rate=skip_by_date.get(d),
                )
            )
        global_query_cache.set(key, results)
        return results

    async def daily_trend_series(
        self,
        days: int = 30,
        *,
        period_label: str = "",
        period_days: int | None = None,
    ) -> DailyTrendSeries:
        """C-13 · the daily trend as a calendar series, gaps included.

        The same rows :meth:`daily_trend` returns — no second query — laid over
        the window they were measured against, one point per calendar day.  A day
        the ``daily_listening`` view has no row for is a **gap**: it is marked
        ``present=False`` and carries no value, so a chart drawn from this payload
        can only break its line where the data breaks, never smooth across it.

        The window ends at the data anchor (``DATA_ANCHOR_DATE``, else the newest
        play) and runs back ``days`` calendar days, so it is measured against the
        dataset rather than the wall clock (KI-006).  ``date.today()`` is only
        reachable when there is no anchor *and* no rows at all — an empty window,
        which the surface renders as its empty state.

        ``provenance.coverage`` is the series' own coverage of that window:
        present days over calendar days.  Its ``rows`` is what the query returned,
        which the acceptance test checks against the present points.
        """
        rows = await self.daily_trend(days=days)
        last_row_day = max((row.date for row in rows), default=None)
        window_end = self._data_anchor_date or last_row_day or date.today()
        window_start, window_end = trailing_window_bounds(window_end, days)
        label = period_label or f"last {days} days"
        return build_daily_series(
            ((row.date, row.plays, row.hours) for row in rows),
            window_start=window_start,
            window_end=window_end,
            period_days=period_days or days,
            period_label=label,
            query="get_daily_trend",
        )

    async def platform_breakdown(self) -> list[PlatformUsageItem]:
        """Return aggregate listening metrics per platform.

        Results are cached for 300 seconds (configurable via
        ``global_query_cache``).
        """
        key = self._cache_key("platform_breakdown")
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        rows = await self._fetch_all(get_platform_breakdown())
        results = [
            PlatformUsageItem(
                platform=str(r["platform"]),
                plays=self._coerce_int(r["plays"]),
                hours=round(self._coerce_float(r["hours"]), 2),
            )
            for r in rows
        ]
        global_query_cache.set(key, results)
        return results

    async def platform_families(self) -> list[PlatformFamilyItem]:
        """Return platform usage grouped into human families.

        Raw Spotify device strings (``Windows 10 (10.0.18362``, ``iOS 17.4
        (iPhone15,2)``, ``Partner Spotify Web Player;;1.0.0``) are normalised by
        :mod:`spotify_ai.analytics.platforms`.  Each family carries its raw
        devices so the UI can keep a "View raw devices (N)" drawer.
        """
        key = self._cache_key("platform_families")
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        raw = await self.platform_breakdown()
        families, _devices = normalize_platform_rows(
            [(item.platform, item.plays, item.hours) for item in raw]
        )
        total_plays = sum(family.plays for family in families) or 1
        results = [
            PlatformFamilyItem(
                family=family.family,
                plays=family.plays,
                hours=round(family.hours, 2),
                share=round(family.plays / total_plays * 100.0, 1),
                devices=[
                    PlatformDeviceItem(
                        label=device.label,
                        plays=device.plays,
                        hours=round(device.hours, 2),
                    )
                    for device in family.devices
                ],
            )
            for family in families
        ]
        global_query_cache.set(key, results)
        return results

    async def period_totals(self, period_days: int) -> TotalStats:
        """The same five KPI numbers, counted over the trailing window.

        ``total_stats`` is lifetime, so the dashboard's KPI row ignored the
        period selector: a page at ``?period=7d`` showed the same 16 plays as
        "All time" while the trend chart on the same screen said 4.  Plays,
        hours and both unique counts come from the range query here; the span
        stays lifetime because it describes the dataset, not the window, and
        the tile says so.
        """
        import datetime as _dt

        window = normalize_window_days(period_days)
        anchor = self._data_anchor_date
        to_date = anchor if anchor is not None else _dt.date.today()
        if isinstance(to_date, str):
            to_date = _dt.date.fromisoformat(to_date)
        from_date, to_date = trailing_window_bounds(to_date, window)

        key = self._cache_key(
            "period_totals", period_days=window, to=to_date.isoformat()
        )
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        stats = await self.listening_stats(from_date, to_date)
        lifetime = await self.total_stats()
        result = TotalStats(
            total_plays=stats.total_plays,
            total_hours=stats.total_hours,
            timespan_years=lifetime.timespan_years,
            unique_artists=stats.unique_artists,
            unique_tracks=stats.unique_tracks,
            avg_daily_plays=round(stats.total_plays / window, 2),
        )
        global_query_cache.set(key, result)
        return result

    async def total_stats(self) -> TotalStats:
        """Return overall lifetime statistics.

        Results are cached for 300 seconds (configurable via
        ``global_query_cache``).
        """
        key = self._cache_key("total_stats")
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached
        total_plays_row = await self._fetch_one(get_total_plays())
        total_hours_row = await self._fetch_one(get_total_hours())
        unique_artists_row = await self._fetch_one(get_total_unique_artists())
        unique_tracks_row = await self._fetch_one(get_total_unique_tracks())
        span_row = await self._fetch_one(get_timespan_years())
        avg_daily_row = await self._fetch_one(get_avg_daily_plays())

        result = TotalStats(
            total_plays=self._coerce_int(
                total_plays_row["total_plays"] if total_plays_row else 0
            ),
            total_hours=round(
                self._coerce_float(
                    total_hours_row["total_hours"] if total_hours_row else 0
                ),
                2,
            ),
            unique_artists=self._coerce_int(
                unique_artists_row["unique_artists"] if unique_artists_row else 0
            ),
            unique_tracks=self._coerce_int(
                unique_tracks_row["unique_tracks"] if unique_tracks_row else 0
            ),
            timespan_years=round(
                self._coerce_float(span_row["timespan_years"] if span_row else 0), 2
            ),
            avg_daily_plays=round(
                self._coerce_float(
                    avg_daily_row["avg_daily_plays"] if avg_daily_row else 0
                ),
                2,
            ),
        )
        global_query_cache.set(key, result)
        return result

    async def streak(self, period_days: int = 365) -> ListeningStreak:
        """Return current and longest listening streaks.

        Handles DB errors gracefully by returning default zeros when the
        database row is unavailable.

        Parameters
        ----------
        period_days:
            Trailing window for streak computation (default 365).
        """
        params: dict[str, object] = {}
        if self._data_anchor_date is not None:
            params["data_anchor"] = self._data_anchor_date
        try:
            row = await self._fetch_one(
                get_listening_streak(period_days=period_days), params or None
            )
        except Exception:  # noqa: BLE001
            row = None

        if row is None:
            return ListeningStreak(
                current_streak_days=0,
                longest_streak_days=0,
                streak_start=None,
                streak_end=None,
            )

        return ListeningStreak(
            current_streak_days=self._coerce_int(row.get("current_streak", 0)),
            longest_streak_days=self._coerce_int(row.get("longest_streak", 0)),
            streak_start=(
                row["streak_start"] if row.get("streak_start") is not None else None
            ),
            streak_end=(
                row["streak_end"] if row.get("streak_end") is not None else None
            ),
        )

    @staticmethod
    def _coerce_date(val: Any) -> date | None:
        """Convert a database date/date-string/datetime to ``datetime.date``."""
        if val is None:
            return None
        if isinstance(val, datetime):
            return val.date()
        if isinstance(val, date):
            return val
        try:
            return date.fromisoformat(str(val))
        except ValueError:
            return None

    async def streak_calendar(
        self, period_days: int = YEAR_DAYS, tz: str | None = None
    ) -> StreakCalendar:
        """C-14 · a year of daily listening as a heatmap, with current/longest streaks.

        One read of the *materialised* ``daily_listening`` view answers both
        halves: its rows are the days that have plays, and the streak maths runs
        on exactly those days.  Every other day of the window becomes a level-0
        cell, so the heatmap shows the gaps rather than only the hot days.

        The window ends at the data anchor, never at the wall clock (KI-006):
        this dataset stops in the past, so a wall-clock year would be empty.  The
        anchor is also the calendar's "today" for deciding whether the last run
        is still alive; when the service was built without one,
        :func:`spotify_ai.analytics.streak.local_today` supplies the local date —
        which is the only place the local timezone can change a streak, and the
        reason ``tz`` is a parameter rather than an assumption.

        Unlike :meth:`streak` (which is deliberately uncached for the dashboard's
        poll) this is a page-level panel and is cached with the rest of them.
        """
        effective_tz = tz or _display_timezone()
        key = self._cache_key(
            "streak_calendar", period_days=period_days, tz=effective_tz
        )
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        params: dict[str, object] = {}
        if self._data_anchor_date is not None:
            params["data_anchor"] = self._data_anchor_date
        rows = await self._fetch_all(
            get_streak_calendar(days=period_days), params or None
        )

        plays: dict[date, int] = {}
        hours: dict[date, float] = {}
        for row in rows:
            day = self._coerce_date(row.get("listen_date"))
            if day is None:
                continue
            plays[day] = self._coerce_int(row.get("total_plays"))
            hours[day] = self._coerce_float(row.get("total_hours"))

        today = self._data_anchor_date or local_today(effective_tz)
        # The window's last day is the newest day that actually has data, or the
        # configured anchor when it reaches further; either way it comes from the
        # data, so an empty result still renders a year rather than nothing.
        newest = max(plays) if plays else None
        candidates = [d for d in (self._data_anchor_date, newest) if d is not None]
        end = max(candidates) if candidates else today
        start = end - timedelta(days=max(period_days, 1) - 1)

        # The heatmap and the streak maths cover exactly the same days.  When the
        # configured anchor reaches past the newest play, the fetched window can
        # hold a day the grid will not draw; counting it would report a streak
        # that is not visible in any cell.
        plays = {day: n for day, n in plays.items() if start <= day <= end}
        hours = {day: h for day, h in hours.items() if start <= day <= end}

        grid = build_calendar(plays, hours, start=start, end=end)
        summary = compute_streaks(plays, today=today)

        calendar = StreakCalendar(
            window_start=grid.start,
            window_end=grid.end,
            weeks=grid.weeks,
            leading_blanks=grid.leading_blanks,
            days=[
                StreakCalendarDay(
                    day=cell.day,
                    plays=cell.plays,
                    hours=cell.hours,
                    level=cell.level,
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
            headline_sentence=streak_sentence(summary.current.days),
            timezone=effective_tz,
        )
        global_query_cache.set(key, calendar)
        return calendar

    # ------------------------------------------------------------------
    # Year in review (C-12)
    # ------------------------------------------------------------------

    async def _year_index(self, tz: str) -> list[YearReviewYear]:
        """The years the data holds, newest first — C-12's picker source.

        One grouped read of ``listening_history`` (the same local-calendar rule
        the review itself applies, so the two cannot disagree about a play either
        side of a New Year's midnight).  Cached with the other page-level reads.
        """
        key = self._cache_key("year_review_index", tz=tz)
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        rows = await self._fetch_all(get_year_review_index(tz=tz))
        index = [
            YearReviewYear(
                year=self._coerce_int(row["year"]),
                plays=self._coerce_int(row["plays"]),
                hours=round(self._coerce_float(row["hours"]), 2),
                active_days=self._coerce_int(row["active_days"]),
                has_data=self._coerce_int(row["plays"]) > 0,
                promised=is_promised(self._coerce_int(row["year"])),
            )
            for row in rows
        ]
        global_query_cache.set(key, index)
        return index

    @staticmethod
    def _picker_years(index: list[YearReviewYear]) -> list[YearReviewYear]:
        """The offered years, each with what the index holds for it.

        The list is :func:`spotify_ai.analytics.year_review.offered_years` — the
        promised range unioned with the data — and a promised year the index has
        no row for is offered with zeroes and ``has_data=False``, which is what
        the picker marks and what the review's own empty state then explains.
        """
        known = {row.year: row for row in index}
        return [
            known.get(
                year,
                YearReviewYear(
                    year=year,
                    plays=0,
                    hours=0.0,
                    active_days=0,
                    has_data=False,
                    promised=is_promised(year),
                ),
            )
            for year in offered_years(row.year for row in index)
        ]

    async def year_in_review(
        self,
        year: int | None = None,
        limit: int = 10,
        tz: str | None = None,
    ) -> YearInReview:
        """C-12 · one calendar year of listening, with its real top items.

        The year is resolved against the data, not against the wall clock: the
        request's own year when it names one (even a year this app holds nothing
        for — that renders the honest empty state), otherwise the newest year the
        index has a play in.

        A year with data costs five reads — the totals, the twelve months, and
        the three leaderboards — all of them on the year's own window
        (``make_timestamptz`` bounds in the display timezone; see
        :func:`spotify_ai.db.queries.get_year_review_totals`).  A year *without*
        data costs none of them: there is nothing to count, so the payload is
        built from the empty state rather than from five empty queries.

        ``empty_message`` and ``headline_sentence`` are the same sentence when
        there is nothing to show, and both come from
        :func:`spotify_ai.analytics.year_review.empty_sentence` — one sentence
        with one source, so the page and the export cannot say different things
        about the same empty year.

        ``percentage`` on a genre is its share of the year's *plays*, the same
        denominator :meth:`genre_distribution` uses, and can therefore sum past
        100 across genres: a play counts once per genre its artist carries.
        """
        effective_tz = tz or _display_timezone()
        key = self._cache_key("year_in_review", year=year, limit=limit, tz=effective_tz)
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        index = await self._year_index(effective_tz)
        picker = self._picker_years(index)
        chosen = requested_year(year, (row.year for row in index if row.has_data))
        entry = next((row for row in index if row.year == chosen), None)

        if entry is None or not entry.has_data:
            review = YearInReview(
                year=chosen,
                window_label=year_window_label(chosen),
                timezone=effective_tz,
                promised=is_promised(chosen),
                has_data=False,
                empty_message=empty_sentence(chosen),
                headline_sentence=empty_sentence(chosen),
                years=picker,
                first_year=picker[-1].year,
                last_year=picker[0].year,
            )
            global_query_cache.set(key, review)
            return review

        totals = await self._fetch_one(get_year_review_totals(chosen, effective_tz))
        month_rows = await self._fetch_all(get_year_review_months(chosen, effective_tz))
        artist_rows = await self._fetch_all(
            get_year_review_top_artists(chosen, effective_tz, limit=limit)
        )
        track_rows = await self._fetch_all(
            get_year_review_top_tracks(chosen, effective_tz, limit=limit)
        )
        genre_rows = await self._fetch_all(
            get_year_review_top_genres(chosen, effective_tz, limit=limit)
        )

        plays = self._coerce_int((totals or {}).get("plays")) or entry.plays
        hours = round(self._coerce_float((totals or {}).get("hours")), 2)
        active_days = self._coerce_int((totals or {}).get("active_days"))
        skipped = self._coerce_int((totals or {}).get("skipped_plays"))
        genre_total = plays or 1

        top_artists = [
            TopArtistResponse(
                name=row["name"],
                plays=self._coerce_int(row["plays"]),
                hours=round(self._coerce_float(row["hours"]), 2),
                genre_hint=row.get("genre_hint"),
                artist_id=self._coerce_int(row["artist_id"]) or None,
            )
            for row in artist_rows
        ]
        top_tracks = [
            TopTrackResponse(
                name=row["name"],
                artist_name=row["artist_name"],
                plays=self._coerce_int(row["plays"]),
                hours=round(self._coerce_float(row["hours"]), 2),
                track_id=self._coerce_int(row["track_id"]) or None,
                spotify_id=spotify_track_id(row.get("spotify_uri")),
                spotify_uri=row.get("spotify_uri"),
            )
            for row in track_rows
        ]
        top_genres = [
            GenreDistribution(
                genre=row["genre"],
                plays=self._coerce_int(row["plays"]),
                percentage=round(self._coerce_int(row["plays"]) / genre_total * 100, 1),
            )
            for row in genre_rows
        ]

        review = YearInReview(
            year=chosen,
            window_label=year_window_label(chosen),
            timezone=effective_tz,
            promised=is_promised(chosen),
            has_data=plays > 0,
            empty_message="" if plays > 0 else empty_sentence(chosen),
            headline_sentence=headline_sentence(
                year=chosen,
                plays=plays,
                hours=hours,
                active_days=active_days,
                top_artist=top_artists[0].name if top_artists else None,
                top_artist_plays=top_artists[0].plays if top_artists else 0,
            ),
            total_plays=plays,
            total_hours=hours,
            active_days=active_days,
            unique_artists=self._coerce_int((totals or {}).get("unique_artists")),
            unique_tracks=self._coerce_int((totals or {}).get("unique_tracks")),
            skipped_plays=skipped,
            skip_rate=round(skipped / plays, 4) if plays else 0.0,
            months=[
                YearReviewMonth(
                    month=month.month,
                    label=month.label,
                    plays=month.plays,
                    hours=month.hours,
                    share=month.share,
                )
                for month in year_months(
                    chosen,
                    {
                        self._coerce_int(row["month"]): (
                            self._coerce_int(row["plays"]),
                            self._coerce_float(row["hours"]),
                        )
                        for row in month_rows
                    },
                )
            ],
            top_artists=top_artists,
            top_tracks=top_tracks,
            top_genres=top_genres,
            years=picker,
            first_year=picker[-1].year,
            last_year=picker[0].year,
        )
        global_query_cache.set(key, review)
        return review

    async def search_catalog(self, query: str, limit: int = 20) -> list[SearchResult]:
        """One ranked search across tracks, artists, albums and playlists (E-9).

        Rows carry their kind, the second line a surface may render
        (``subtitle``) and the bare Spotify id when the row has a real one, so
        the caller needs no second lookup.  Ranking lives in
        :func:`spotify_ai.db.queries.search_catalog`.

        Not cached, as the track search it replaces was not: a search is a
        keystroke, the pattern space is unbounded, and caching every prefix a
        user types would only evict the dashboard's own keys.
        """
        term = query.strip() if query else ""
        if not term:
            return []
        rows = await self._fetch_all(search_catalog(query=term, limit=limit))
        return [
            SearchResult(
                id=self._coerce_int(r["id"]),
                name=r["name"],
                kind=r["kind"],
                artist_name=r["subtitle"] if r["kind"] == "track" else "",
                subtitle=r["subtitle"],
                spotify_id=search_entity_id(r.get("spotify_uri")),
                duration_ms=self._coerce_int(r["duration_ms"])
                if r.get("duration_ms") is not None
                else None,
                display=r["display"],
            )
            for r in rows
        ]

    async def library_grid(
        self,
        *,
        sort: str = "custom",
        ownership: str = "all",
        query: str | None = None,
        filters: TrackFilters | None = None,
    ) -> LibraryGrid:
        """The library's playlist grid, its counts and its applied state (D-1, **D-4**).

        One statement reads the grid and carries the per-filter counts on its
        rows; the counts-only statement runs **only** when the grid came back
        empty, because a grid with no rows cannot carry them (see
        :func:`spotify_ai.db.queries.library_grid`).  A normal page load
        therefore reads ``playlist_tracks`` once.

        ``filters`` is a resolved D-4 filter set and narrows the grid to the
        playlists that *contain* a matching track; the counts narrow with it, so
        the chips and the grid never disagree about what is on screen.

        Not cached, for E-9's reason: the search box makes the key space
        unbounded, and caching the term-less page alongside the search would
        evict the dashboard's own entries to serve a page a back tap re-renders.
        Measured 2026-09-28 on the campaign's database: 983–1,967 ms server-side
        for the term-less grid, essentially all of it the unindexed
        ``playlist_tracks`` aggregate the ownership classification needs.

        Args:
            sort: ``custom``, ``name`` or ``recency``; anything else raises, and
                the *page* is the layer that resolves a bad query string.
            ownership: ``all``, ``owned`` or ``followed``.
            query: the name filter; blank means no filter.
            filters: a resolved D-4 filter set, or ``None`` for the whole shelf.
        """
        term = (query or "").strip()
        rows = await self._fetch_all(
            library_grid(sort=sort, ownership=ownership, query=term, filters=filters)
        )
        if rows:
            counts = LibraryCounts(
                total=self._coerce_int(rows[0]["matched_total"]),
                owned=self._coerce_int(rows[0]["matched_owned"]),
                followed=self._coerce_int(rows[0]["matched_followed"]),
            )
        else:
            counts = await self.library_counts(term, filters)
        return LibraryGrid(
            cards=[
                LibraryPlaylist(
                    id=self._coerce_int(r["id"]),
                    name=r["name"],
                    description=r["description"],
                    spotify_url=spotify_playlist_url(r["spotify_id"]),
                    track_count=self._coerce_int(r["track_count"]),
                    total_duration_ms=self._coerce_int(r["total_duration_ms"]),
                    last_modified=r["last_modified"],
                    ownership=r["ownership"],
                    image_url=r["image_url"] if "image_url" in r.keys() else None,
                )
                for r in rows
            ],
            counts=counts,
            sort=sort,
            filter=ownership,
            query=term,
        )

    async def library_counts(
        self, query: str | None = None, filters: TrackFilters | None = None
    ) -> LibraryCounts:
        """How many playlists each library filter shows for *query* (D-1, **D-4**).

        The page's fallback when the grid is empty, and the count a test can
        compare against an independently derived one.  With *filters* applied the
        three numbers count the *matching* playlists — the "result count updates
        as filters change" half of D-4's acceptance, measurable without a
        browser.
        """
        term = (query or "").strip()
        row = await self._fetch_one(library_counts(term, filters))
        if row is None:
            return LibraryCounts()
        return LibraryCounts(
            total=self._coerce_int(row["total"]),
            owned=self._coerce_int(row["owned"]),
            followed=self._coerce_int(row["followed"]),
        )

    async def liked_tracks(
        self, limit: int = LIKED_TRACKS_LIMIT_DEFAULT
    ) -> list[dict[str, Any]]:
        """The newest Liked Songs, for the Discover hub's rail.

        One small indexed statement over ``saved_tracks``; a save made today
        shows up on Discover without opening the library.
        """
        rows = await self._fetch_all(liked_tracks_query(limit=max(1, int(limit))))
        return [dict(row) for row in rows]

    async def genre_tags(self, limit: int = GENRE_OPTION_LIMIT) -> list[str]:
        """The genre tags the library's artists carry, for D-4's chips (D-4).

        Cached, unlike the grid: the key space is one integer and the result
        changes only when the genre sync writes — not with a search term.  The
        statement is a 484 ms aggregate (measured 2026-09-28), and the sheet
        renders these tags on every library and playlist render, so the cache is
        what keeps a filter chip from costing a scan of ``artists`` per page.
        """
        limit = max(1, int(limit))
        key = self._cache_key("genre_tags", limit=limit)
        cached = global_query_cache.get(key)
        if cached is not None:
            return list(cached)
        rows = await self._fetch_all(genre_tags(limit))
        tags = [str(r["tag"]) for r in rows]
        global_query_cache.set(key, tags)
        return tags

    # ------------------------------------------------------------------
    # Playlist detail (D-2)
    # ------------------------------------------------------------------

    async def playlist_detail(
        self,
        playlist_id: int,
        limit: int = PLAYLIST_TRACKS_LIMIT_DEFAULT,
        cursor: str | None = None,
        now: datetime | None = None,
        filters: TrackFilters | None = None,
    ) -> PlaylistDetail | None:
        """One playlist's metadata and one ordered page of its tracks (D-2).

        ``None`` means "there is no such playlist" and only that: the page
        answers 404 for it.  A playlist with no tracks, no addition moments and
        no feature rows still returns a ``PlaylistDetail`` — those are three
        different absences, and the page states each in its own words rather
        than 404-ing a playlist the grid just listed.

        ``cursor`` is the token the previous page handed out as
        ``next_cursor``; ``None`` asks for the first page.  Paging is keyset on
        ``(position, playlist_track_id)``, so an insert between two requests
        cannot make the reader see a row twice or miss one — see
        :func:`spotify_ai.analytics.cursor.encode_playlist_cursor`.

        A malformed cursor is treated as "no cursor" and logged, not raised: the
        page then renders the playlist's first page, which is the honest
        degradation and never a silent *half* honouring of the token.

        Three statements, in this order: the header (whose absence is the 404),
        the page, then the feature averages.  Not cached — a playlist's
        membership changes as the sync imports, and the detail page is a
        destination a back tap re-renders, not a hot aggregate.

        Args:
            playlist_id: ``user_playlists.id``.
            limit: page size; clamped to
                :data:`~spotify_ai.db.queries.PLAYLIST_TRACKS_LIMIT_MAX`.
            cursor: the previous page's cursor, or ``None``.
            now: the reference instant for the rows' relative labels; the wall
                clock when omitted.  Tests pass it to pin the phrases.
            filters: a resolved D-4 filter set, or ``None`` for the whole
                playlist.  With one applied, ``filtered_count`` is how many of
                the playlist's tracks match it — a fourth read, run only when
                there is a filter, because the rows cannot carry a count that has
                to survive an empty page.
        """
        header = await self._fetch_one(playlist_header(playlist_id))
        if header is None:
            return None

        page_size = max(1, min(int(limit), PLAYLIST_TRACKS_LIMIT_MAX))
        bounds: tuple[int, int] | None
        try:
            bounds = decode_playlist_cursor(cursor)
        except InvalidCursor as exc:
            log.warning("playlist_detail: ignoring an unreadable cursor (%s)", exc)
            bounds = None

        after_position, after_id = bounds if bounds is not None else (None, None)
        rows = await self._fetch_all(
            playlist_tracks_page(
                playlist_id,
                limit=page_size,
                after_position=after_position,
                after_id=after_id,
                filters=filters,
            )
        )
        filtered_count: int | None = None
        if filters is not None and filters.is_active:
            counted = await self._fetch_one(
                playlist_filtered_track_count(playlist_id, filters)
            )
            filtered_count = (
                self._coerce_int(counted["matched_tracks"]) if counted else 0
            )
        reference = now if now is not None else datetime.now(dt_timezone.utc)
        mapped = [
            PlaylistTrackRow(
                playlist_track_id=self._coerce_int(r["playlist_track_id"]),
                position=self._coerce_int(r["position"]),
                track_id=self._coerce_int(r["track_id"]),
                name=r["name"],
                artist_name=r["artist_name"],
                genre=r["genre"],
                duration_ms=r["duration_ms"],
                added_at=r["added_at"],
                added_at_label=(
                    relative_time(r["added_at"], reference)
                    if r["added_at"] is not None
                    else None
                ),
                added_by=r["added_by"],
                spotify_id=spotify_track_id(r["spotify_uri"]),
                spotify_uri=r["spotify_uri"],
            )
            for r in rows
        ]
        feature_row = await self._fetch_one(playlist_feature_averages(playlist_id))
        feature_averages = None
        if feature_row is not None and self._coerce_int(
            feature_row["tracks_with_features"]
        ):
            feature_averages = PlaylistFeatureAverages(**feature_row)
        # A cursor only when the page came back full: a short page is the end of
        # the playlist, and a cursor past it would invite an empty request.
        next_cursor = (
            encode_playlist_cursor(mapped[-1].position, mapped[-1].playlist_track_id)
            if len(mapped) == page_size
            else None
        )
        return PlaylistDetail(
            id=self._coerce_int(header["id"]),
            name=header["name"],
            description=header["description"],
            spotify_id=header["spotify_id"],
            spotify_url=spotify_playlist_url(header["spotify_id"]),
            last_modified=header["last_modified"],
            ownership=header["ownership"],
            owner=header["owner"],
            account=header["account"],
            track_count=self._coerce_int(header["track_count"]),
            total_duration_ms=self._coerce_int(header["total_duration_ms"]),
            first_added_at=header["first_added_at"],
            last_added_at=header["last_added_at"],
            feature_averages=feature_averages,
            rows=mapped,
            next_cursor=next_cursor,
            limit=page_size,
            filtered_count=filtered_count,
            image_url=header["image_url"] if "image_url" in header.keys() else None,
        )

    async def playlist_insights(
        self,
        playlist_id: int,
        limit: int = PLAYLIST_INSIGHTS_LIMIT_DEFAULT,
    ) -> PlaylistInsights | None:
        """One playlist crossed with the whole play history (roadmap **D-6**).

        ``None`` means "there is no such playlist" and only that — the same
        contract as :meth:`playlist_detail`, so the page answers 404 for it and
        not for a database it could not read.

        The join is ``playlist_tracks`` ⋈ ``listening_history`` **on
        ``track_id``**: the history has no playlist column, so the only way a
        play reaches a playlist is through its track.  Everything is counted per
        *distinct track* for that reason, while the membership-row counts stay
        the playlist's own shape (a track listed twice is two rows, one track).

        Eight statements, each one figure per column — the header (whose absence
        is the 404), the coverage, the tempo and mood distributions, D-2's
        feature averages over the same tracks, the artist concentration, the
        per-track plays (first and last play each) and the neglected list.  The
        page renders only what these return; no number is derived in Python, so
        each one can be traced to the query that produced it.

        Not cached: a playlist's membership moves as the sync imports, and this
        is a destination page rather than a hot aggregate.

        Args:
            playlist_id: ``user_playlists.id``.
            limit: list size for the three ranked lists; clamped to
                :data:`~spotify_ai.db.queries.PLAYLIST_INSIGHTS_LIMIT_MAX`.
        """
        header = await self._fetch_one(playlist_header(playlist_id))
        if header is None:
            return None
        list_size = max(1, min(int(limit), PLAYLIST_INSIGHTS_LIMIT_MAX))

        coverage_row = await self._fetch_one(playlist_play_coverage(playlist_id))
        tempo_row = await self._fetch_one(playlist_tempo_distribution(playlist_id))
        mood_row = await self._fetch_one(playlist_mood_distribution(playlist_id))
        feature_row = await self._fetch_one(playlist_feature_averages(playlist_id))
        artist_rows = await self._fetch_all(
            playlist_artist_concentration(playlist_id, limit=list_size)
        )
        play_rows = await self._fetch_all(
            playlist_track_plays(playlist_id, limit=list_size)
        )
        neglected_rows = await self._fetch_all(
            playlist_never_played(playlist_id, limit=list_size)
        )

        feature_averages = None
        if feature_row is not None and self._coerce_int(
            feature_row["tracks_with_features"]
        ):
            feature_averages = PlaylistFeatureAverages(**feature_row)

        tempo = (
            [
                PlaylistTempoShare(
                    bucket=name,
                    label=label,
                    track_count=self._coerce_int(tempo_row[name.lower()]),
                    share=self._coerce_float(tempo_row[f"{name.lower()}_share"]),
                )
                for name, label, _low, _high in TEMPO_EDGES
            ]
            if tempo_row is not None
            else []
        )
        mood = (
            [
                PlaylistMoodShare(
                    quadrant=name,
                    track_count=self._coerce_int(mood_row[name.lower()]),
                    share=self._coerce_float(mood_row[f"{name.lower()}_share"]),
                )
                for name in MOOD_QUADRANTS
            ]
            if mood_row is not None
            else []
        )
        # The concentration rides on every artist row; an empty playlist has no
        # artist rows, and then there is nothing to concentrate.
        concentration = PlaylistConcentration()
        if artist_rows:
            first = artist_rows[0]
            concentration = PlaylistConcentration(
                distinct_artists=self._coerce_int(first["distinct_artists"]),
                tracks=self._coerce_int(first["total_tracks"]),
                top_artist=first["top_artist"],
                top_tracks=self._coerce_int(first["top_tracks"]),
                top_share=self._coerce_float(first["top_share"]),
                herfindahl=self._coerce_float(first["herfindahl"]),
            )

        return PlaylistInsights(
            playlist_id=self._coerce_int(header["id"]),
            name=header["name"],
            coverage=PlaylistPlayCoverage(
                tracks=self._coerce_int(coverage_row["tracks"]),
                distinct_tracks=self._coerce_int(coverage_row["distinct_tracks"]),
                played_tracks=self._coerce_int(coverage_row["played_tracks"]),
                never_played_tracks=self._coerce_int(
                    coverage_row["never_played_tracks"]
                ),
                total_plays=self._coerce_int(coverage_row["total_plays"]),
                total_ms_played=self._coerce_int(coverage_row["total_ms_played"]),
                first_play_at=coverage_row["first_play_at"],
                last_play_at=coverage_row["last_play_at"],
                plays_per_played_track=self._coerce_float(
                    coverage_row["plays_per_played_track"]
                ),
                played_share=self._coerce_float(coverage_row["played_share"]),
            ),
            feature_averages=feature_averages,
            tempo=tempo,
            tracks_with_tempo=(
                self._coerce_int(tempo_row["tracks_with_tempo"])
                if tempo_row is not None
                else 0
            ),
            mood=mood,
            tracks_with_mood=(
                self._coerce_int(mood_row["tracks_with_mood"])
                if mood_row is not None
                else 0
            ),
            artists=[
                PlaylistArtistShare(
                    artist_name=r["artist_name"],
                    tracks=self._coerce_int(r["tracks"]),
                    share=self._coerce_float(r["share"]),
                )
                for r in artist_rows
            ],
            concentration=concentration,
            most_played=[
                PlaylistTrackPlay(
                    track_id=self._coerce_int(r["track_id"]),
                    position=self._coerce_int(r["position"]),
                    name=r["name"],
                    artist_name=r["artist_name"],
                    spotify_id=spotify_track_id(r["spotify_uri"]),
                    spotify_uri=r["spotify_uri"],
                    duration_ms=r["duration_ms"],
                    play_count=self._coerce_int(r["play_count"]),
                    ms_played=self._coerce_int(r["ms_played"]),
                    first_play_at=r["first_play_at"],
                    last_play_at=r["last_play_at"],
                )
                for r in play_rows
            ],
            neglected=[
                PlaylistNeglectedTrack(
                    track_id=self._coerce_int(r["track_id"]),
                    position=self._coerce_int(r["position"]),
                    name=r["name"],
                    artist_name=r["artist_name"],
                    spotify_id=spotify_track_id(r["spotify_uri"]),
                    spotify_uri=r["spotify_uri"],
                    duration_ms=r["duration_ms"],
                )
                for r in neglected_rows
            ],
            limit=list_size,
        )

    # ------------------------------------------------------------------
    # Playlist studio (D-5) — the editing block's one read
    # ------------------------------------------------------------------

    async def studio_preview(self, request: EditRequest) -> StudioPreview:
        """Read the playlists *request* names and return the edit it describes (D-5).

        One method, because the editing block has exactly one read shape: for each
        playlist, its name and the length of its membership list
        (:func:`spotify_ai.db.queries.playlist_edit_source`) and then its rows in
        the playlist's own order, up to ``request.read_limit``
        (:func:`spotify_ai.db.queries.playlist_edit_rows`).  Rows carry a ``LEFT``
        join's ``(unknown)`` rather than being dropped, so every count this method
        returns can be checked against the playlist's own length.

        The rows are tagged with the source they came from (``source``/``source_index``
        as *request* ordered the playlists, not as a dictionary happened to key
        them), because a merge's preview has to be able to say which playlist each
        removal cost — and because a caller reading the payload should not have to
        join it back to ``sources`` to find out.

        A playlist the library does not hold is **not** skipped: it is passed to
        :func:`spotify_ai.playlist_studio.preview.assemble` as missing, which makes
        the preview say so and the page answer 404.  Nothing is written: this is
        D-5's preview, and D-9 owns the write-back.
        """
        sources: list[PlaylistSource] = []
        missing: list[int] = []
        for index, playlist_id in enumerate(request.playlist_ids):
            header = await self._fetch_one(playlist_edit_source(playlist_id))
            if header is None:
                missing.append(playlist_id)
                continue
            name = str(header["name"] or f"playlist {playlist_id}")
            rows = await self._fetch_all(
                playlist_edit_rows(playlist_id, request.read_limit)
            )
            sources.append(
                PlaylistSource(
                    playlist_id=playlist_id,
                    name=name,
                    rows=tuple(
                        EditTrack(**row, source=name, source_index=index)
                        for row in rows
                    ),
                    rows_total=self._coerce_int(header["rows"]),
                )
            )
        return assemble(request, tuple(sources), missing=tuple(missing))

    async def export_history(
        self, period_days: int = 365, limit: int = 100
    ) -> list[HistoryExportRow]:
        """Return recent plays for the CSV export, newest first.

        Not cached: the export is a one-off download whose window and limit the
        caller chooses, and caching every combination would only evict the
        dashboard's own keys.
        """
        stmt = get_history_export(period_days=period_days, limit=limit)
        rows = await self._fetch_all(stmt)
        return [HistoryExportRow(**r) for r in rows]

    # ------------------------------------------------------------------
    # Playback history (C-5)
    # ------------------------------------------------------------------

    def _history_rows(
        self, rows: list[dict[str, Any]], reference: datetime
    ) -> list[PlaybackHistoryRow]:
        """Rows of the history, with their relative labels computed here.

        The label is built on the server, from each row's ``observed_at``, and
        rides on the row (``observed_at_label``) — so the page, the fragment and
        the track context page all render one phrase produced by one function,
        and a client that never runs JavaScript still reads "a day ago".
        ``spotify_id`` is derived once here, through the shared
        :func:`spotify_track_id`, so a synthetic ``local:`` URI keeps the row's
        documented search fallback instead of a 404 deep link (KI-027).
        """
        return [
            PlaybackHistoryRow(
                play_id=self._coerce_int(r["play_id"]),
                observed_at=r["observed_at"],
                observed_at_label=relative_time(r["observed_at"], reference),
                track_id=self._coerce_int(r["track_id"]),
                name=r["name"],
                artist_name=r["artist_name"],
                genre=r["genre"],
                source=r["source"],
                platform=r["platform"],
                ms_played=self._coerce_int(r["ms_played"]),
                skipped=r["skipped"],
                spotify_id=spotify_track_id(r["spotify_uri"]),
                spotify_uri=r["spotify_uri"],
            )
            for r in rows
        ]

    async def recent_plays(
        self,
        limit: int = PLAYBACK_HISTORY_LIMIT_DEFAULT,
        cursor: str | None = None,
        now: datetime | None = None,
    ) -> PlaybackHistoryPage:
        """One page of the playback history, newest first, cursor-paged (C-5).

        ``cursor`` is the token :attr:`PlaybackHistoryPage.next_cursor` handed
        out with the previous page; ``None`` asks for the newest page.  Paging is
        keyset, not offset, so a play that arrives between two requests cannot
        make the reader see a row twice or miss one — see
        :mod:`spotify_ai.analytics.cursor` for why, and for what the id in the
        cursor is for.

        A malformed cursor is treated as "no cursor" and logged, not raised: the
        alternative is a 500 on a URL a reader can reach by editing the query
        string, and the honest degradation (show the newest page) is what the
        page can explain.  It is never silently *half* honoured.

        Not cached.  A cache is exactly what would break the acceptance
        criterion this method exists for: the point of the history is that a
        play you just made appears at the top on reload.
        """
        page_size = max(1, min(int(limit), PLAYBACK_HISTORY_LIMIT_MAX))
        bounds: tuple[datetime, int] | None
        try:
            bounds = decode_cursor(cursor)
        except InvalidCursor as exc:
            log.warning("recent_plays: ignoring an unreadable cursor (%s)", exc)
            bounds = None

        before_ts, before_id = bounds if bounds is not None else (None, None)
        rows = await self._fetch_all(
            get_recent_plays(limit=page_size, before_ts=before_ts, before_id=before_id)
        )
        reference = now if now is not None else datetime.now(dt_timezone.utc)
        raw_history = self._history_rows(rows, reference)
        history = self._dedupe_recent_plays(raw_history)
        # A cursor is handed out only when the raw page came back full: a short
        # page is the end of the history, and using raw_history[-1] keeps keyset
        # paging stable even when adjacent live_poller/Spotify duplicates collapse.
        next_cursor = (
            encode_cursor(raw_history[-1].observed_at, raw_history[-1].play_id)
            if len(raw_history) == page_size
            else None
        )
        return PlaybackHistoryPage(
            rows=history, next_cursor=next_cursor, limit=page_size
        )

    @staticmethod
    def _dedupe_recent_plays(
        rows: list[Any], *, window_seconds: int = 180
    ) -> list[Any]:
        """Collapse overlapping live_poller and Spotify sync plays for the same track.

        When the live scrobbler records a completed play and Spotify's
        ``/recently-played`` sync imports the same spin moments later, both rows
        share the same track within a short window.  Keep the first (preferring
        a non-``live_poller`` row if two adjacent entries fall inside the window).
        """
        if len(rows) <= 1:
            return rows
        deduped: list[Any] = []
        for row in rows:
            key = (getattr(row, "spotify_uri", None) or "").strip().lower() or (
                f"{(getattr(row, 'name', '') or '').strip().lower()}::"
                f"{(getattr(row, 'artist_name', '') or '').strip().lower()}"
            )
            obs = getattr(row, "observed_at", None)
            src = (getattr(row, "source", "") or "").strip().lower()
            merged = False
            if key and obs is not None and deduped:
                prev = deduped[-1]
                prev_key = (
                    getattr(prev, "spotify_uri", None) or ""
                ).strip().lower() or (
                    f"{(getattr(prev, 'name', '') or '').strip().lower()}::"
                    f"{(getattr(prev, 'artist_name', '') or '').strip().lower()}"
                )
                prev_obs = getattr(prev, "observed_at", None)
                prev_src = (getattr(prev, "source", "") or "").strip().lower()
                if (
                    prev_key == key
                    and prev_obs is not None
                    and abs((prev_obs - obs).total_seconds()) <= window_seconds
                    and (src == "live_poller" or prev_src == "live_poller")
                    and src != prev_src
                ):
                    if prev_src == "live_poller" and src != "live_poller":
                        deduped[-1] = row
                    merged = True
            if not merged:
                deduped.append(row)
        return deduped

    # ------------------------------------------------------------------
    # Time machine / anniversaries and the rediscovery queue (C-11)
    # ------------------------------------------------------------------

    async def time_machine(
        self,
        on: date | None = None,
        window_days: int = TIME_MACHINE_WINDOW_DEFAULT,
        rediscovery_years: int = REDISCOVERY_YEARS_DEFAULT,
        rediscovery_limit: int = REDISCOVERY_LIMIT_DEFAULT,
        now: datetime | None = None,
    ) -> TimeMachine:
        """C-11 · *"this week in 2013"*, the anniversaries, and what to rediscover.

        ``on`` is the day the view is centred on; ``window_days`` is how far
        either side of it counts as "on/around that date".  Every year the
        history covers gets a row for *its* window — the anchor's month and day
        in that year, ± ``window_days`` — which is what makes the same
        September week of 2011, 2013 and 2019 comparable, and what makes each
        row legitimately *"this week in 2013"* rather than *"this one day"*.

        Three reads, one page.  The year rows come from
        :func:`~spotify_ai.db.queries.get_anniversary_windows` (one row per
        year, including years whose window is empty — ``0`` is an answer), the
        plays inside them from
        :func:`~spotify_ai.db.queries.get_anniversary_plays` (capped per year in
        SQL), and the queue from
        :func:`~spotify_ai.db.queries.get_rediscovery_queue`.

        The *anchor is the data*, never the wall clock (KI-006): this dataset
        stops in the past, so "not played in five years" measured from today
        would name the whole library, and "thirteen years ago" would be wrong by
        however long the history has been stopped.  ``on`` defaults to the data
        anchor — the newest play's day — and the rediscovery threshold is always
        ``rediscovery_years`` before it, even when the caller is browsing some
        other year, because the queue is about *now*, not about the date on
        screen.

        ``now`` is the reference the relative labels are rendered against, so a
        test pins them instead of racing the clock.
        """
        window = max(0, min(int(window_days), TIME_MACHINE_WINDOW_MAX))
        threshold_years = max(1, int(rediscovery_years))
        limit = max(1, min(int(rediscovery_limit), REDISCOVERY_LIMIT_MAX))
        reference = now if now is not None else datetime.now(dt_timezone.utc)

        data_anchor = self._data_anchor_date
        if data_anchor is None:
            anchor_row = await self._fetch_one(get_data_anchor())
            data_anchor = (
                self._coerce_date(anchor_row["data_anchor"]) if anchor_row else None
            )
        if data_anchor is None:
            # No anchor in the settings and no play to read one from: the wall
            # clock is the only date left, and it is stated rather than hidden.
            data_anchor = reference.date()
        anchor = on or data_anchor

        year_rows = await self._fetch_all(
            get_anniversary_windows(
                on_month=anchor.month, on_day=anchor.day, window_days=window
            )
        )
        play_rows = await self._fetch_all(
            get_anniversary_plays(
                on_month=anchor.month,
                on_day=anchor.day,
                window_days=window,
                per_year_limit=ANNIVERSARY_PLAYS_PER_YEAR,
            )
        )
        rediscovery_rows = await self._fetch_all(
            get_rediscovery_queue(
                cutoff=_years_before(data_anchor, threshold_years), limit=limit
            )
        )

        plays_by_year: dict[int, list[dict[str, Any]]] = {}
        for play in play_rows:
            plays_by_year.setdefault(
                self._coerce_int(play["anniversary_year"]), []
            ).append(play)

        years: list[AnniversaryYear] = []
        for row in year_rows:
            year = self._coerce_int(row["year"])
            start = self._coerce_date(row["window_start"])
            end = self._coerce_date(row["window_end"])
            if start is None or end is None:
                continue
            years.append(
                AnniversaryYear(
                    year=year,
                    years_ago=max(0, data_anchor.year - year),
                    window_start=start,
                    window_end=end,
                    plays=self._coerce_int(row["plays"]),
                    hours=round(self._coerce_float(row["hours"]), 2),
                    distinct_tracks=self._coerce_int(row["distinct_tracks"]),
                    matches=self._history_rows(plays_by_year.get(year, []), reference),
                )
            )

        start, end = anniversary_window(anchor, window)
        return TimeMachine(
            anchor=anchor,
            window_days=window,
            window_start=start,
            window_end=end,
            window_label=window_label(start, end),
            years=years,
            years_with_plays=sum(1 for year in years if year.plays > 0),
            data_anchor=data_anchor,
            rediscovery_years=threshold_years,
            rediscovery=[
                RediscoveryTrack(
                    track_id=self._coerce_int(row["track_id"]),
                    name=row["name"],
                    artist_name=row["artist_name"],
                    genre=row["genre"],
                    spotify_id=spotify_track_id(row["spotify_uri"]),
                    spotify_uri=row["spotify_uri"],
                    last_played_at=row["last_played_at"],
                    last_played_label=relative_time(row["last_played_at"], reference),
                    years_since=_years_between(
                        self._coerce_date(row["last_played_at"]) or data_anchor,
                        data_anchor,
                    ),
                    total_plays=self._coerce_int(row["total_plays"]),
                )
                for row in rediscovery_rows
            ],
        )

    async def track_context(
        self,
        track_id: int,
        now: datetime | None = None,
        history_limit: int = TRACK_CONTEXT_HISTORY_LIMIT,
        memory_limit: int = TRACK_CONTEXT_MEMORY_LIMIT,
    ) -> TrackContext | None:
        """Everything *Open context* opens for one track (C-5), or ``None``.

        ``None`` means "there is no such track" and only that: the page answers
        404 for it.  A track that exists but has no features row, no plays or no
        matching memories still returns a ``TrackContext`` — those are three
        different absences and the page states each one, rather than 404ing a
        track the history just listed.

        The memories are matched by text (see
        :func:`spotify_ai.db.queries.get_related_memories` for why, and for what
        F-9 will replace it with); the four queries are issued in sequence
        because the memory match needs the track's name and artist, which the
        first one answers.
        """
        header = await self._fetch_one(get_track_header(track_id))
        if header is None:
            return None

        reference = now if now is not None else datetime.now(dt_timezone.utc)
        feature_row = await self._fetch_one(get_track_audio_features(track_id))
        history = self._history_rows(
            await self._fetch_all(
                get_track_play_history(track_id, limit=history_limit)
            ),
            reference,
        )
        memories = await self._fetch_all(
            get_related_memories(
                header["name"], header["artist_name"], limit=memory_limit
            )
        )
        last_played_at = header["last_played_at"]
        return TrackContext(
            track_id=self._coerce_int(header["track_id"]),
            name=header["name"],
            artist_name=header["artist_name"],
            genre=header["genre"],
            spotify_id=spotify_track_id(header["spotify_uri"]),
            spotify_uri=header["spotify_uri"],
            duration_ms=header["duration_ms"],
            total_plays=self._coerce_int(header["total_plays"]),
            first_played_at=header["first_played_at"],
            last_played_at=last_played_at,
            last_played_label=(
                relative_time(last_played_at, reference)
                if last_played_at is not None
                else None
            ),
            features=TrackFeatureSet(**feature_row) if feature_row else None,
            history=history,
            memories=[
                TrackMemory(
                    id=self._coerce_int(r["id"]),
                    memory_type=r["memory_type"],
                    memory_text=r["memory_text"],
                    created_at=r["created_at"],
                    created_at_label=relative_time(r["created_at"], reference),
                )
                for r in memories
            ],
        )

    async def similar_songs(
        self,
        seed_track_id: int,
        *,
        mood: str = DEFAULT_MOOD.slug,
        limit: int = DEFAULT_LIMIT,
    ) -> SimilarSongs | None:
        """E-2's ranked *Similar songs* list for one seed and one mood.

        ``None`` means "there is no such track" and only that — the page answers
        404, exactly as C-5's track page does.  A track that exists but cannot
        seed a list (no normalised 12-d vector) and a mood whose cut-off leaves
        nothing both return a ``SimilarSongs`` with ``rows == []`` and the
        reason stated: those are different absences from a missing track, and
        the third one — a read that failed — is neither, which is why this
        method raises rather than answering "nothing" (the page renders its
        degraded state for that).

        **Not cached**, for the reason E-9's search is not: the key space is one
        entry per track in the library (54,091 played, 84,205 catalogued), and a
        300 s cache over an unbounded key space only evicts the dashboard's own
        keys (I-10's list of named caches does not grow one).  The query itself
        is measured at 63–889 ms depending on the mood (see
        :func:`spotify_ai.db.queries.similar_tracks`).
        """
        chosen = mood_filter(mood)
        size = max(1, min(int(limit), MAX_LIMIT))
        seed_row = await self._fetch_one(similar_seed(seed_track_id))
        if seed_row is None:
            return None

        seed = SimilarSeedTrack(
            track_id=self._coerce_int(seed_row["track_id"]),
            name=seed_row["name"],
            artist_name=seed_row["artist_name"] or "",
            spotify_id=spotify_track_id(seed_row["spotify_uri"]),
            spotify_uri=seed_row["spotify_uri"],
            duration_ms=seed_row["duration_ms"],
            has_features=bool(seed_row["has_features"]),
            has_vibe=bool(seed_row["has_vibe"]),
        )
        coverage = await self._fetch_one(vibe_vector_coverage())
        coverage_model = VibeCoverage(
            with_vectors=self._coerce_int((coverage or {}).get("with_vectors")),
            tracks=self._coerce_int((coverage or {}).get("tracks")),
        )

        if not seed.has_features:
            return SimilarSongs(
                seed=seed,
                mood=chosen.slug,
                mood_label=chosen.label,
                mood_predicate=chosen.predicate_label,
                rows=[],
                empty_reason=(
                    "This track cannot seed a list: the library holds no usable "
                    "12-d feature vector for it (no features row, or a "
                    "degenerate all-zero one), so there is nothing to measure "
                    "other tracks against."
                ),
                coverage=coverage_model,
                limit=size,
            )

        rows = await self._fetch_all(
            similar_tracks(
                seed.track_id,
                mood_column=chosen.column,
                mood_threshold=chosen.threshold,
                limit=size,
            )
        )
        ranked = [
            SimilarTrack(
                track_id=self._coerce_int(row["track_id"]),
                name=row["name"],
                artist_name=row["artist_name"] or "",
                spotify_id=spotify_track_id(row["spotify_uri"]),
                spotify_uri=row["spotify_uri"],
                duration_ms=row["duration_ms"],
                feature_similarity=self._coerce_float(row["feature_similarity"]),
                vibe_similarity=(
                    None
                    if row["vibe_similarity"] is None
                    else self._coerce_float(row["vibe_similarity"])
                ),
                score=self._coerce_float(row["score"]),
                why=explain(
                    feature_similarity=self._coerce_float(row["feature_similarity"]),
                    vibe_similarity=(
                        None
                        if row["vibe_similarity"] is None
                        else self._coerce_float(row["vibe_similarity"])
                    ),
                    mood=chosen,
                    mood_value=mood_evidence(row, chosen),
                ),
                energy=row["energy"],
                valence=row["valence"],
                danceability=row["danceability"],
                instrumentalness=row["instrumentalness"],
            )
            for row in rows
        ]
        return SimilarSongs(
            seed=seed,
            mood=chosen.slug,
            mood_label=chosen.label,
            mood_predicate=chosen.predicate_label,
            rows=ranked,
            empty_reason=(
                None
                if ranked
                else (
                    f"Nothing in the library passes {chosen.label} "
                    f"({chosen.predicate_label}), so this mood has no rows to "
                    "rank. Try ANY."
                )
            ),
            coverage=coverage_model,
            limit=size,
        )

    # ------------------------------------------------------------------
    # E-7 · Mood DJ / vibe radio — the session and its skip loop
    # ------------------------------------------------------------------

    async def mood_dj(
        self,
        seed_track_id: int,
        *,
        mood: str = DEFAULT_MOOD.slug,
        length: Any = None,
        skipped: Any = None,
    ) -> MoodDjStream | None:
        """One Mood DJ session's stream, with its skips already applied (E-7).

        ``None`` means "there is no such track" and only that — the page answers
        404, exactly as E-2's screen does.  A seed that exists but cannot seed
        (no usable 12-d vector) and a mood whose cut-off leaves nothing return a
        ``MoodDjStream`` with ``rows == []`` and ``empty_reason`` set; a *read*
        that failed is neither, so this raises and the page renders its degraded
        state for it.

        The loop, in order: the seed and the mood decide the candidate pool
        (E-2's ranking, one projection wider — see
        :func:`spotify_ai.db.queries.mood_dj_pool`); the tracks this session has
        already skipped are resolved to their artists in one small read
        (:func:`spotify_ai.db.queries.mood_dj_skipped_artists`); then
        :func:`spotify_ai.services.mood_dj.build_stream` drops the skipped
        tracks and demotes every other track by those artists.  Every step is a
        function of the address, so the same URL always renders the same stream
        and the back button undoes a skip.

        **Not cached**, for E-2's own reason and one more: the key space is one
        entry per ``(track, mood, length, skip-list)``, and the skip list makes
        it unbounded — a 300 s cache over that only evicts the dashboard's own
        keys.
        """
        chosen = load_mood(mood)
        size = length_value(length)
        skipped_ids = parse_skipped(skipped)
        seed_row = await self._fetch_one(similar_seed(seed_track_id))
        if seed_row is None:
            return None

        seed = SimilarSeedTrack(
            track_id=self._coerce_int(seed_row["track_id"]),
            name=seed_row["name"],
            artist_name=seed_row["artist_name"] or "",
            spotify_id=spotify_track_id(seed_row["spotify_uri"]),
            spotify_uri=seed_row["spotify_uri"],
            duration_ms=seed_row["duration_ms"],
            has_features=bool(seed_row["has_features"]),
            has_vibe=bool(seed_row["has_vibe"]),
        )
        coverage = await self._fetch_one(vibe_vector_coverage())
        coverage_model = VibeCoverage(
            with_vectors=self._coerce_int((coverage or {}).get("with_vectors")),
            tracks=self._coerce_int((coverage or {}).get("tracks")),
        )

        session = DjSession(
            seed_track_id=seed.track_id,
            mood=chosen,
            length=size,
            skipped_track_ids=skipped_ids,
        )
        if not seed.has_features:
            return MoodDjStream(
                seed=seed,
                mood=chosen.slug,
                mood_label=chosen.label,
                mood_predicate=chosen.predicate_label,
                rows=[],
                empty_reason=(
                    "This track cannot start a stream: the library holds no "
                    "usable 12-d feature vector for it (no features row, or a "
                    "degenerate all-zero one), so there is nothing to measure "
                    "the pool against."
                ),
                length=size,
                skipped_track_ids=list(skipped_ids),
                coverage=coverage_model,
            )

        artist_ids: list[int] = []
        if skipped_ids:
            artist_rows = await self._fetch_all(
                mood_dj_skipped_artists(list(skipped_ids))
            )
            artist_ids = [
                self._coerce_int(row["artist_id"])
                for row in artist_rows
                if row.get("artist_id") is not None
            ]
        session = DjSession(
            seed_track_id=seed.track_id,
            mood=chosen,
            length=size,
            skipped_track_ids=skipped_ids,
            skipped_artist_ids=tuple(artist_ids),
        )

        pool = await self._fetch_all(
            mood_dj_pool(
                seed.track_id,
                mood_column=chosen.column,
                mood_threshold=chosen.threshold,
                limit=session.pool_limit,
            )
        )
        candidates = [
            DjCandidate(
                track_id=self._coerce_int(row["track_id"]),
                name=row["name"],
                artist_id=(
                    None
                    if row.get("artist_id") is None
                    else self._coerce_int(row["artist_id"])
                ),
                artist_name=row["artist_name"] or "",
                spotify_uri=row["spotify_uri"],
                duration_ms=row["duration_ms"],
                feature_similarity=self._coerce_float(row["feature_similarity"]),
                vibe_similarity=(
                    None
                    if row["vibe_similarity"] is None
                    else self._coerce_float(row["vibe_similarity"])
                ),
                energy=row["energy"],
                valence=row["valence"],
                danceability=row["danceability"],
                instrumentalness=row["instrumentalness"],
            )
            for row in pool
        ]
        picks = build_stream(candidates, session)
        rows = [
            MoodDjPick(
                position=pick.position,
                track_id=pick.track_id,
                name=pick.name,
                artist_id=pick.candidate.artist_id,
                artist_name=pick.artist_name,
                spotify_id=spotify_track_id(pick.candidate.spotify_uri),
                spotify_uri=pick.candidate.spotify_uri,
                duration_ms=pick.candidate.duration_ms,
                feature_similarity=pick.candidate.feature_similarity,
                vibe_similarity=pick.candidate.vibe_similarity,
                base_score=pick.candidate.base_score,
                score=pick.score,
                penalty=pick.penalty,
                why=pick.why,
                energy=pick.candidate.energy,
                valence=pick.candidate.valence,
                danceability=pick.candidate.danceability,
                instrumentalness=pick.candidate.instrumentalness,
            )
            for pick in picks
        ]
        return MoodDjStream(
            seed=seed,
            mood=chosen.slug,
            mood_label=chosen.label,
            mood_predicate=chosen.predicate_label,
            rows=rows,
            empty_reason=None if rows else no_rows_reason(session),
            length=size,
            skipped_track_ids=list(skipped_ids),
            skipped_artist_ids=artist_ids,
            coverage=coverage_model,
        )

    # ------------------------------------------------------------------
    # E-6 · Releases — new albums and singles from the followed artists
    # ------------------------------------------------------------------

    async def new_releases(
        self,
        *,
        window_days: int = releases_surface.WINDOW_DAYS,
        limit: int = releases_surface.DEFAULT_LIMIT,
        now: datetime | None = None,
    ) -> NewReleases:
        """What the release ingest stored, scored and deduplicated (E-6).

        Two reads, in this order: the category's own ``sync_state`` row — *when*
        it last worked and *what* it stored — and the scored rows over that same
        stored payload.  The first is also what makes the page's staleness banner
        answerable: ``now`` is injectable so a test can move the clock against a
        recorded ``last_run_at`` and assert the banner appears and disappears
        without waiting for a real interval to pass.

        The list is *new music*: every row the statement returns that we already
        hold tracks from is counted (``already_held_count``) and left out of
        ``rows``, which is why the statement returns them at all — a surface that
        filtered in SQL could not say how many it left out.  Because the
        statement orders new rows first, the limit can only ever cut a held row,
        so the drawn list is the first ``limit`` *new* rows.

        ``rows == []`` is not an error: ``empty_reason`` picks between the four
        absences (never ingested, nothing stored, nothing in the window, all of
        it already ours), and a *read* that failed raises instead — the page
        renders its degraded state for that one (E-3's rule).

        Not cached: the statement is one pass over at most ``MAX_STORED_RELEASES``
        JSONB records, and the freshness it reports is the point of the surface —
        a cached copy would report a fresh list over a stale ingest.
        """
        window = max(1, min(int(window_days), releases_surface.WINDOW_MAX_DAYS))
        size = max(1, min(int(limit), releases_surface.MAX_LIMIT))
        cache_key = (
            self._cache_key("new_releases", window=window, limit=size)
            if now is None
            else None
        )
        if cache_key is not None:
            cached = global_query_cache.get(cache_key)
            if cached is not None:
                return cached
        state = await self._fetch_one(new_releases_state(releases_surface.SOURCE))
        rows = await self._fetch_all(
            new_releases_for_followed_artists(
                releases_surface.SOURCE, limit=size, window_days=window
            )
        )

        stored = self._coerce_int((state or {}).get("stored_releases"))
        has_profile = bool((state or {}).get("has_profile"))
        counts = rows[0] if rows else {}
        in_window = self._coerce_int(counts.get("in_window_count"))
        new_count = self._coerce_int(counts.get("new_count"))
        already_held = self._coerce_int(counts.get("already_held_count"))
        if rows:
            stored = self._coerce_int(counts.get("stored_count")) or stored

        listed: list[ReleaseRow] = []
        for row in rows:
            held = self._coerce_int(row.get("held_tracks"))
            if held:
                continue
            artist_signal_value = self._coerce_float(row.get("artist_signal"))
            genre_signal_value = self._coerce_float(row.get("genre_signal"))
            listed.append(
                ReleaseRow(
                    album_id=str(row.get("album_id") or ""),
                    album_uri=row.get("album_uri"),
                    spotify_url=spotify_album_url(row.get("album_uri")),
                    name=str(row.get("name") or ""),
                    artist_id=self._coerce_int(row.get("artist_id")),
                    artist_name=str(row.get("artist_name") or ""),
                    album_type=str(row.get("album_type") or ""),
                    release_date=str(row.get("release_date") or ""),
                    release_date_precision=str(row.get("release_date_precision") or ""),
                    released_on=row.get("released_on"),
                    total_tracks=self._coerce_int(row.get("total_tracks")),
                    held_tracks=held,
                    already_held=bool(held),
                    score=self._coerce_float(row.get("score")),
                    artist_signal=artist_signal_value,
                    genre_signal=genre_signal_value,
                    artist_rank=(
                        None
                        if row.get("artist_rank") is None
                        else int(row["artist_rank"])
                    ),
                    artist_plays=(
                        None
                        if row.get("artist_plays") is None
                        else int(row["artist_plays"])
                    ),
                    artist_score=(
                        None
                        if row.get("artist_score") is None
                        else self._coerce_float(row.get("artist_score"))
                    ),
                    matched_genre=row.get("matched_genre"),
                    why=releases_surface.explain(
                        has_profile=has_profile,
                        artist_name=str(row.get("artist_name") or ""),
                        artist_rank=(
                            None
                            if row.get("artist_rank") is None
                            else int(row["artist_rank"])
                        ),
                        artist_plays=(
                            None
                            if row.get("artist_plays") is None
                            else int(row["artist_plays"])
                        ),
                        artist_signal_value=artist_signal_value,
                        matched_genre=row.get("matched_genre"),
                        genre_signal_value=genre_signal_value,
                    ),
                )
            )

        ingest = self._release_ingest(state, now=now)
        shown = len(listed)
        result = NewReleases(
            rows=listed,
            window_days=window,
            window_choices=list(releases_surface.WINDOW_CHOICES),
            window_sentence=releases_surface.window_sentence(window),
            order_words=new_releases_order_words(),
            dedup_sentence=releases_surface.dedup_sentence(
                already_held, shown + already_held
            ),
            truncation_sentence=(
                releases_surface.truncation_sentence(shown, new_count, size)
                if new_count > shown
                else None
            ),
            empty_reason=self._releases_empty_reason(
                state=state,
                stored=stored,
                new_count=new_count,
                already_held=already_held,
                shown=shown,
                window=window,
            ),
            profile_reason=None if has_profile else releases_surface.NO_PROFILE_REASON,
            has_profile=has_profile,
            limit=size,
            stored_count=stored,
            in_window_count=in_window,
            new_count=new_count,
            already_held_count=already_held,
            shown=shown,
            truncated=new_count > shown,
            ingest=ingest,
        )
        if cache_key is not None:
            global_query_cache.set(cache_key, result)
        return result

    @staticmethod
    def _releases_empty_reason(
        *,
        state: dict[str, Any] | None,
        stored: int,
        new_count: int,
        already_held: int,
        shown: int,
        window: int,
    ) -> str | None:
        """Which absence the empty list is, in the surface's own words.

        The four are different answers: nothing was ever fetched, a run stored
        nothing, what is stored is older than the window, or everything in the
        window is already in the catalogue.  An empty list with rows in ``shown``
        needs no reason at all.
        """
        if shown or new_count:
            return None
        if state is None:
            return releases_surface.NEVER_INGESTED_REASON
        if not stored:
            return releases_surface.NOTHING_STORED_REASON
        if already_held:
            return releases_surface.all_held_reason(already_held, window)
        # Nothing in the window, and nothing held either: the stored set is simply
        # older than the window (a stored release with no date is outside every
        # window, which is the same answer for the reader).
        return releases_surface.nothing_in_window_reason(window, stored)

    def _release_ingest(
        self, state: dict[str, Any] | None, *, now: datetime | None = None
    ) -> ReleaseIngest:
        """The category's freshness, from the row the ingest wrote (criterion 3).

        One rule, one implementation: ``ingest_health.assess`` is what G-7's
        banner and the rail's own ``run_due`` read, so this surface cannot call a
        category fresh that the ingest's own health table calls late.
        """
        health = ingest_health.assess(
            releases_surface.SOURCE,
            interval=releases_surface.SOURCE_INTERVAL_SECONDS,
            last_run_at=(state or {}).get("last_run_at"),
            last_status=(state or {}).get("last_status"),
            last_error=(state or {}).get("last_error"),
            now=now,
        )
        return ReleaseIngest(
            source=health.source,
            label=health.label,
            interval_seconds=health.interval_seconds,
            interval_label=health.interval_label,
            last_success_at=health.last_success_at,
            last_attempt_at=health.last_attempt_at,
            last_status=health.last_status,
            last_error=health.last_error,
            age_seconds=health.age_seconds,
            stale=health.stale,
            ever_run=state is not None,
            last_success_label=health.last_success_label,
            overdue_label=health.overdue_label,
            sentence=releases_surface.ingest_sentence(
                label=health.label,
                interval_label=health.interval_label,
                last_success_label=health.last_success_label,
                overdue_label=health.overdue_label,
                stale=health.stale,
                ever_run=state is not None,
            ),
            stored_releases=self._coerce_int((state or {}).get("stored_releases")),
            artists_asked=_optional_int((state or {}).get("artists_asked")),
            fetched=_optional_int((state or {}).get("fetched")),
            fetched_at=(state or {}).get("fetched_at"),
            error_count=self._coerce_int((state or {}).get("error_count")),
        )

    async def similar_seed_picks(
        self, query: str = "", *, limit: int = SEED_PICK_LIMIT
    ) -> SeedPicks:
        """The seeds the chooser offers: a search's matches, or the most played.

        IMG-11 is entered with nothing chosen, so the screen offers the owner's
        most-played tracks — the ones "you love" the seed is supposed to be —
        and a name lookup for anything else.  The search reuses E-9's one
        catalogue search restricted to tracks, so the app grows no second search
        field.  Nothing here is cached (E-9's keystroke reason applies verbatim).
        """
        term = (query or "").strip()
        if not term:
            rows = await self._fetch_all(most_played_seed_tracks(limit=limit))
            return SeedPicks(
                query="",
                picks=[
                    SeedPick(
                        track_id=self._coerce_int(row["track_id"]),
                        name=row["name"],
                        artist_name=row["artist_name"] or "",
                        spotify_id=spotify_track_id(row["spotify_uri"]),
                        spotify_uri=row["spotify_uri"],
                        duration_ms=row["duration_ms"],
                        plays=self._coerce_int(row["plays"]),
                    )
                    for row in rows
                ],
            )
        rows = await self._fetch_all(
            search_catalog(query=term, limit=limit, kinds=("track",))
        )
        return SeedPicks(
            query=term,
            picks=[
                SeedPick(
                    track_id=self._coerce_int(row["id"]),
                    name=row["name"],
                    artist_name=row["subtitle"] or "",
                    spotify_id=search_entity_id(row["spotify_uri"]),
                    spotify_uri=row["spotify_uri"],
                    duration_ms=row["duration_ms"],
                    plays=None,
                )
                for row in rows
            ],
        )

    # ------------------------------------------------------------------
    # D-3 · Create similar — a proposed playlist from the taste model
    # ------------------------------------------------------------------

    async def _taste_artist_affinity(
        self,
    ) -> tuple[dict[int, float], float, int | None]:
        """The newest profile's artist affinity, read off the event loop (D-3).

        ``TasteEngine`` is sync SQL over a sync session — the shape C-10's
        session detail has — so this read runs in a worker thread through the
        same ``sync_session_factory`` bridge ``web/pages.py`` uses, and the app
        grows no second way to reach the taste model.  The lookup is
        ``TasteEngine._affinity_weights`` unchanged, so the number this item
        calls *affinity* is the profile ranker's own.

        ``({}, 0.0, None)`` means "no profile is stored": every row's taste term
        is then the neutral 0, which the plan states rather than hides.
        """
        # Imported here, not at module scope: ``db.session`` reaches this module
        # through ``observability.instruments`` → ``analytics.telemetry`` →
        # ``analytics/__init__``, so a top-level import of it is a cycle — and a
        # cycle that only bites when this module is imported *first* (a test that
        # collects one file), which is the worst kind.
        from spotify_ai.db.session import sync_session_factory

        def _run() -> tuple[dict[int, float], float, int | None]:
            with sync_session_factory() as db:
                profile = TasteEngine.latest_profile(db)
                if profile is None:
                    return {}, 0.0, None
                weights = TasteEngine._affinity_weights(profile)
                scores = {
                    int(artist_id): float(value)
                    for artist_id, value in (weights.get("artist_scores") or {}).items()
                }
                version = profile.get("version")
                return (
                    scores,
                    float(weights.get("max_artist") or 0.0),
                    None if version is None else int(version),
                )

        return await asyncio.to_thread(_run)

    async def create_similar_preview(
        self, request: CreateSimilarRequest
    ) -> CreateSimilarPlan | None:
        """D-3's proposed playlist for one source and one mood.

        ``None`` means "there is no such track/playlist" and only that — the
        page answers 404, exactly as C-5's track page and D-2's playlist page
        do.  A source that exists but cannot seed a list (no usable 12-d vector
        among its tracks) and a mood whose cut-off leaves nothing both return a
        plan with ``rows == []`` and the reason stated; a *read* that failed is
        neither, which is why this method raises rather than answering
        "nothing".

        **Nothing here writes.**  The plan is the preview the item's third
        criterion demands; creating the playlist on Spotify is D-9's job behind
        A-11's scope check, and no code on this path calls Spotify at all.

        **Reproducible by construction.**  The source's centroid is averaged in
        a sorted order and rendered at four decimals, the candidate pool is
        ordered by a total order in SQL, and :func:`rank_rows` re-orders it by
        ``(-score, track_id)`` — so the same source, mood, size and stored
        profile give the same list.  The only inputs are those four.

        **Not cached**, for E-2's reason: the key space is one entry per track
        plus one per playlist, and a cache over an unbounded key space only
        evicts the dashboard's own entries (I-10's named caches do not grow).
        """
        chosen = request.mood_object
        size = request.size

        # ── The source: one track, or a playlist's own ordered rows ──────────
        playlist_rows: int | None = None
        seed_row: dict[str, Any] | None = None
        if request.kind == SOURCE_PLAYLIST:
            playlist_id = request.playlist_id
            if playlist_id is None:
                return None
            header = await self._fetch_one(playlist_edit_source(playlist_id))
            if header is None:
                return None
            playlist_rows = self._coerce_int(header["rows"])
            membership = await self._fetch_all(
                playlist_edit_rows(playlist_id, SOURCE_TRACK_LIMIT)
            )
            source_ids = [
                self._coerce_int(row["track_id"])
                for row in membership
                if row["track_id"] is not None
            ]
            source_name = header["name"] or ""
        else:
            track_id = request.track_id
            if track_id is None:
                return None
            source_ids = [track_id]
            source_name = ""

        source_tracks = (
            await self._fetch_all(create_similar_source_tracks(source_ids))
            if source_ids
            else []
        )
        if not source_tracks:
            return None
        if request.kind == SOURCE_SEED:
            seed_row = source_tracks[0]
            source_name = seed_row["name"] or ""

        # ── The centroid: sorted summation, so the sum does not depend on order
        feature_vectors: list[list[float]] = []
        vibe_vectors: list[list[float]] = []
        with_features = 0
        with_vibe = 0
        for row in source_tracks:
            feature = parse_vector(row.get("feature_vector"))
            if feature is not None and has_direction(feature):
                with_features += 1
                feature_vectors.append(feature)
            vibe = parse_vector(row.get("vibe_vector"))
            if vibe is not None and has_direction(vibe):
                with_vibe += 1
                vibe_vectors.append(vibe)
        feature_centroid = centroid(feature_vectors)
        vibe_centroid = centroid(vibe_vectors)

        coverage = await self._fetch_one(vibe_vector_coverage())
        coverage_model = VibeCoverage(
            with_vectors=self._coerce_int((coverage or {}).get("with_vectors")),
            tracks=self._coerce_int((coverage or {}).get("tracks")),
        )
        source = CreateSimilarSource(
            kind=request.kind,
            name=source_name,
            artist_name=(seed_row or {}).get("artist_name") or "",
            track_id=None if request.kind == SOURCE_PLAYLIST else request.track_id,
            playlist_id=None if request.kind == SOURCE_SEED else request.playlist_id,
            spotify_id=(
                None
                if seed_row is None
                else spotify_track_id(seed_row.get("spotify_uri"))
            ),
            spotify_uri=None if seed_row is None else seed_row.get("spotify_uri"),
            duration_ms=None if seed_row is None else seed_row.get("duration_ms"),
            track_count=len(source_tracks),
            playlist_rows=playlist_rows,
            truncated=(
                playlist_rows is not None and playlist_rows > SOURCE_TRACK_LIMIT
            ),
            with_features=with_features,
            with_vibe=with_vibe,
            has_vibe=vibe_centroid is not None,
        )
        plan = {
            "source": source,
            "mood": chosen.slug,
            "mood_label": chosen.label,
            "mood_predicate": chosen.predicate_label,
            "coverage": coverage_model,
            "limit": size,
            "handed_tracks": len(request.handed_tracks),
            "handed_note": HANDED_NOTE if request.handed_tracks else None,
            "taste_weight": TASTE_WEIGHT,
            "source_track_limit": SOURCE_TRACK_LIMIT,
        }

        if feature_centroid is None:
            return CreateSimilarPlan(**plan, rows=[], empty_reason=EMPTY_SOURCE_REASON)

        # ── The candidates, then the taste model's term over them ────────────
        candidate_rows = await self._fetch_all(
            create_similar_candidates(
                vector_text(feature_centroid),
                vibe_vector=(
                    None if vibe_centroid is None else vector_text(vibe_centroid)
                ),
                mood_column=chosen.column,
                mood_threshold=chosen.threshold,
                exclude_ids=source_ids,
                limit=request.pool,
            )
        )
        artist_scores, max_artist, profile_version = await self._taste_artist_affinity()
        ranked = rank_rows(
            candidate_rows,
            subject=source_subject(request.kind, source_name),
            mood=chosen,
            artist_scores=artist_scores,
            max_artist=max_artist,
            limit=size,
        )
        rows = [
            CreateSimilarRow(
                track_id=self._coerce_int(row["track_id"]),
                name=row["name"],
                artist_name=row["artist_name"] or "",
                artist_id=(
                    None
                    if row.get("artist_id") is None
                    else self._coerce_int(row["artist_id"])
                ),
                spotify_id=spotify_track_id(row.get("spotify_uri")),
                spotify_uri=row.get("spotify_uri"),
                duration_ms=row.get("duration_ms"),
                feature_similarity=self._coerce_float(row["feature_similarity"]),
                vibe_similarity=(
                    None
                    if row.get("vibe_similarity") is None
                    else self._coerce_float(row["vibe_similarity"])
                ),
                taste_affinity=self._coerce_float(row["taste_affinity"]),
                score=self._coerce_float(row["score"]),
                why=row["why"],
                energy=row.get("energy"),
                valence=row.get("valence"),
                danceability=row.get("danceability"),
                instrumentalness=row.get("instrumentalness"),
            )
            for row in ranked
        ]
        return CreateSimilarPlan(
            **plan,
            rows=rows,
            empty_reason=None if rows else EMPTY_POOL_REASON,
            profile_version=profile_version,
            profile_note=None if profile_version is not None else NO_PROFILE_NOTE,
        )

    async def monthly_trend(self, period_days: int | None = None) -> list[MonthlyTrend]:
        """Return monthly play counts and hours.

        ``period_days`` restricts the buckets to the page's window; ``None``
        means all history.  Results are cached for 300 seconds (configurable via
        ``global_query_cache``), keyed by the window so a 7-day page cannot be
        served the all-history buckets.
        """
        key = self._cache_key("monthly_trend", period_days=period_days)
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached
        rows = await self._fetch_all(get_monthly_trend(period_days))
        results = [
            MonthlyTrend(
                year_month=r["year_month"],
                month_start=r["month_start"],
                plays=self._coerce_int(r["plays"]),
                hours=round(self._coerce_float(r["hours"]), 2),
            )
            for r in rows
        ]
        global_query_cache.set(key, results)
        return results

    async def day_of_week_breakdown(self) -> list[DayOfWeekBreakdown]:
        """Return listening stats aggregated by day of week.

        Results are cached for 300 seconds (configurable via
        ``global_query_cache``).
        """
        key = self._cache_key("day_of_week_breakdown")
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        rows = await self._fetch_all(get_day_of_week_breakdown())
        results = [
            DayOfWeekBreakdown(
                day_num=self._coerce_int(r["day_num"]),
                day_name=r["day_name"].strip() if r.get("day_name") else "",
                plays=self._coerce_int(r["plays"]),
                hours=round(self._coerce_float(r["hours"]), 2),
                skip_rate=round(self._coerce_float(r["skip_rate"]), 4)
                if r.get("skip_rate") is not None
                else None,
            )
            for r in rows
        ]
        global_query_cache.set(key, results)
        return results

    async def overall_skip_rate(self) -> float | None:
        """Return the global skip rate."""
        row = await self._fetch_one(get_overall_skip_rate())
        if row is None:
            return None
        return round(self._coerce_float(row["skip_rate"]), 4) or None

    async def insights_summary(self) -> InsightsSummary:
        """Combine several endpoint results into a single insights payload.

        Fetches lifetime totals, monthly trend, day-of-week breakdown,
        platform breakdown, skip rate, and all-time top artists/tracks.

        Results are cached for 300 seconds (configurable via
        ``global_query_cache``).
        """
        key = self._cache_key("insights_summary")
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        total_stats = await self.total_stats()
        monthly = await self.monthly_trend()
        dow = await self.day_of_week_breakdown()
        platform = await self.platform_breakdown()
        skip_rate = await self.overall_skip_rate()
        top_artists = await self.top_artists(period_days=3650, limit=20)
        top_tracks = await self.top_tracks(period_days=3650, limit=20)

        result = InsightsSummary(
            total_stats=total_stats,
            monthly_trend=monthly,
            day_of_week=dow,
            platform_breakdown=platform,
            overall_skip_rate=skip_rate,
            top_artists_all_time=top_artists,
            top_tracks_all_time=top_tracks,
        )
        global_query_cache.set(key, result)
        return result

    async def dashboard_summary(self) -> DashboardSummary:
        """Combine several endpoint results into a single dashboard payload.

        Fetches top 10 artists, top 10 tracks, lifetime totals, hourly patterns,
        platform breakdown, and the 30-day trend. Queries run sequentially on
        the shared session (SQLAlchemy async sessions don't support concurrent
        greenlet operations).

        Results are cached for 300 seconds (configurable via
        ``global_query_cache``).
        """
        key = self._cache_key("dashboard_summary")
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached

        top_artists = await self.top_artists(period_days=30, limit=10)
        top_tracks = await self.top_tracks(period_days=30, limit=10)
        total_stats = await self.total_stats()
        hourly_patterns = await self.hourly_patterns()
        platform = await self.platform_breakdown()
        trend = await self.daily_trend(days=30)

        result = DashboardSummary(
            top_artists=top_artists,
            top_tracks=top_tracks,
            total_stats=total_stats,
            hourly_patterns=hourly_patterns,
            platform_breakdown=platform,
            recent_trend=trend,
        )
        global_query_cache.set(key, result)
        return result

    # ------------------------------------------------------------------
    # Artist discography (E-3)
    # ------------------------------------------------------------------

    async def discography_artists(
        self,
        query: str | None = None,
        limit: int = DISCOGRAPHY_ARTIST_LIMIT_DEFAULT,
    ) -> list[DiscographyArtistChoice]:
        """The artists a discography can be asked about, most played first (E-3).

        Deliberately **not** cached: the key space is the artist's name, and a
        cache that grew a key per search term would be a leak with a 300-second
        lifetime (the same reason D-1's grid and E-9's catalogue search are not
        cached).  One statement, whoever asks.
        """
        stmt = discography_artists(
            query=query, limit=max(1, min(int(limit), DISCOGRAPHY_ARTIST_LIMIT_MAX))
        )
        rows = await self._fetch_all(stmt)
        return [
            DiscographyArtistChoice(
                artist_id=self._coerce_int(r["artist_id"]),
                name=r["name"],
                genres=_artist_genres(r.get("genres")),
                spotify_id=r.get("spotify_id")
                or search_entity_id(r.get("spotify_uri")),
                track_count=self._coerce_int(r["tracks"]),
                album_count=self._coerce_int(r["albums"]),
                plays=self._coerce_int(r["plays"]),
                last_played_at=r.get("last_played_at"),
            )
            for r in rows
        ]

    async def discography(
        self,
        artist_id: int,
        limit: int = DISCOGRAPHY_TRACKS_LIMIT_DEFAULT,
    ) -> Discography | None:
        """One artist's whole discography, marked and ordered (E-3).

        ``None`` means "the catalogue has no such artist" and only that: an
        artist we hold no track for still returns a ``Discography``, with a
        coverage block saying ``tracks = 0`` — the distinction C-6 established
        between "not there" and "nothing of theirs is here".

        Two reads, not four: the header statement carries the exhaustive
        totals, and the row statement carries every track with its marks, its
        album and the pre-limit window count.  The album groups are built here
        from those rows in the order the statement produced, so the groups, the
        flat list, the playlist preview and the coverage counts are all one
        reading of one result — they cannot disagree about the order or a mark.

        Not cached, for the same reason as the picker: the surface is reachable
        with any artist's id, and the marks are the point of the page (a cached
        "liked" would be a stale one).
        """
        header = await self._fetch_one(discography_header(artist_id))
        if header is None:
            return None

        rows = await self._fetch_all(
            discography_tracks(
                artist_id,
                has_release_date=ALBUM_RELEASE_DATE_AVAILABLE,
                limit=max(1, min(int(limit), DISCOGRAPHY_TRACKS_LIMIT_MAX)),
            )
        )
        artist_name = header["name"]
        tracks = [self._discography_row(r, artist_name) for r in rows]

        total_tracks = self._coerce_int(rows[0]["total_tracks"]) if rows else 0
        listed = len(tracks)
        marked_owned = [row for row in tracks if row.owned]
        marked_liked = [row for row in tracks if row.liked]
        marked_played = [row for row in tracks if row.played]
        with_features = [row for row in tracks if row.has_features]
        addable = [row for row in tracks if row.spotify_id]
        albums = self._discography_albums(tracks)
        entries: list[DiscographyPlaylistEntry] = []
        for row in tracks:
            if not row.spotify_id:
                continue
            entries.append(
                DiscographyPlaylistEntry(
                    position=len(entries) + 1,
                    track_id=row.track_id,
                    name=row.name,
                    artist_name=row.artist_name,
                    spotify_id=row.spotify_id,
                    spotify_uri=row.spotify_uri or f"spotify:track:{row.spotify_id}",
                    duration_ms=row.duration_ms,
                )
            )

        coverage = DiscographyCoverage(
            tracks=self._coerce_int(header["tracks"]),
            albums=self._coerce_int(header["albums"]),
            tracks_without_album=self._coerce_int(header["tracks_without_album"]),
            plays=self._coerce_int(header["plays"]),
            duration_ms=self._coerce_int(header["duration_ms"]),
            listed_tracks=listed,
            truncated=total_tracks > listed,
            release_date_available=ALBUM_RELEASE_DATE_AVAILABLE,
            order_keys=discography_order_keys(ALBUM_RELEASE_DATE_AVAILABLE),
            liked=len(marked_liked),
            owned=len(marked_owned),
            played=len(marked_played),
            with_features=len(with_features),
            with_spotify_id=len(addable),
            albums_saved=sum(1 for album in albums if album.saved),
        )

        playlist = DiscographyPlaylist(
            entries=entries,
            omitted=[row.name for row in tracks if not row.spotify_id],
            total_duration_ms=sum(row.duration_ms or 0 for row in addable),
        )

        return Discography(
            artist_id=self._coerce_int(header["artist_id"]),
            name=artist_name,
            genres=_artist_genres(header.get("genres")),
            spotify_id=header.get("spotify_id")
            or search_entity_id(header.get("spotify_uri")),
            spotify_url=self._artist_url(header),
            first_played_at=header.get("first_played_at"),
            last_played_at=header.get("last_played_at"),
            albums=albums,
            rows=tracks,
            coverage=coverage,
            playlist=playlist,
            limit=max(1, min(int(limit), DISCOGRAPHY_TRACKS_LIMIT_MAX)),
        )

    @staticmethod
    def _artist_url(header: dict[str, Any]) -> str | None:
        """The artist's page on Spotify, or ``None`` when the id is synthetic.

        ``artists.spotify_uri`` is ``local:artist:<hex>`` for most rows and a
        real id lives in ``artists.spotify_id``; the rule is the one
        :func:`spotify_playlist_url` already follows — a synthetic id links
        nowhere rather than to a page that does not exist.
        """
        entity = header.get("spotify_id") or search_entity_id(header.get("spotify_uri"))
        return f"https://open.spotify.com/artist/{entity}" if entity else None

    def _discography_row(
        self, row: dict[str, Any], artist_name: str
    ) -> DiscographyTrackRow:
        """One rendered row: the marks as booleans, the ids as real ones."""
        return DiscographyTrackRow(
            track_id=self._coerce_int(row["track_id"]),
            name=row["track_name"],
            artist_name=artist_name,
            album_id=(
                self._coerce_int(row["album_id"]) if row.get("album_id") else None
            ),
            album_name=row.get("album_name"),
            album_spotify_uri=row.get("album_spotify_uri"),
            album_saved=bool(row.get("album_saved")),
            spotify_id=spotify_track_id(row.get("track_spotify_uri")),
            spotify_uri=row.get("track_spotify_uri"),
            duration_ms=(
                self._coerce_int(row["duration_ms"])
                if row.get("duration_ms") is not None
                else None
            ),
            liked=bool(row.get("liked")),
            owned=bool(row.get("owned")),
            plays=self._coerce_int(row["plays"]),
            first_played_at=row.get("first_played_at"),
            last_played_at=row.get("last_played_at"),
            has_features=bool(row.get("has_features")),
        )

    @staticmethod
    def _discography_albums(
        tracks: list[DiscographyTrackRow],
    ) -> list[DiscographyAlbum]:
        """Group ordered tracks into albums, keeping the statement's order.

        The grouping is by ``album_id`` in first-seen order, so the albums come
        out in the order the SQL ordered them (the documented rule) rather than
        in an order this function invents.  Album-less tracks form one group of
        their own with ``name = None``; the surface gives it a heading instead
        of inventing an album name for it.
        """
        grouped: dict[int | None, DiscographyAlbum] = {}
        for row in tracks:
            album = grouped.get(row.album_id)
            if album is None:
                album = DiscographyAlbum(
                    album_id=row.album_id,
                    name=row.album_name,
                    spotify_url=(
                        f"https://open.spotify.com/album/"
                        f"{search_entity_id(row.album_spotify_uri)}"
                        if row.album_id is not None
                        and row.album_spotify_uri
                        and search_entity_id(row.album_spotify_uri)
                        else None
                    ),
                    saved=row.album_saved,
                )
                grouped[row.album_id] = album
            album.rows.append(row)
        return list(grouped.values())

        # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # E-4 · Explore genres
    # ------------------------------------------------------------------

    async def genre_explore(
        self,
        genre: str | None = None,
        *,
        limit: int = DEFAULT_PLAYLIST_SIZE,
        genre_limit: int = DEFAULT_GENRE_LIMIT,
    ) -> GenreExplore:
        """E-4's whole answer: the genre list, one genre's affinity and playlist.

        Three reads, each with its own state (E-4's three acceptance criteria):

        * the *menu* — every genre with the owner's play count in it
          (``genre_play_counts``), plus the genreless exclusion count
          (``genreless_played_artists``, KI-011's number).  Both are the same
          for every request and are cached under fixed keys: the menu's key
          space is one entry and the query scans the whole history (measured
          1.3 s on 2026-09-28);
        * with a genre picked, that genre's *affinity ranking*
          (``genre_affinity_artists``) — the owner's top artists in it by their
          own plays in it;
        * and the *playlist*: ``genre_playlist_candidates`` reads the pool and
          :func:`spotify_ai.services.genre_explore.build_playlist` apportions
          the slots across those artists in proportion to their plays.  Not
          cached, for the reason E-2's list is not: the key space is one entry
          per genre tag (thousands of them), and a 300 s cache over it only
          evicts the dashboard's own keys.

        A genre the library does not have is not a failure and is not ``None``:
        it returns a ``GenreExplore`` carrying the menu and ``empty_reason``
        saying no artist here carries the tag — the same distinction E-2 draws
        between a missing track (404) and a list that came back empty.  A *read*
        that failed raises instead, and the page renders its degraded state.
        """
        size = playlist_size(limit)
        menu = await self._genre_menu(genre_limit)
        exclusion = await self._genre_exclusion()
        genres = menu

        picked = (genre or "").strip()
        if not picked:
            return GenreExplore(
                genre=None,
                genres=genres,
                exclusion=exclusion,
                query=GENRE_QUERY_NAME,
                empty_reason=None if genres else no_genres_reason(),
                limit=size,
            )

        # Display the data's own spelling when the menu names the tag (the two
        # sources disagree on capitalisation, and the query matches either way).
        canonical = next(
            (row.genre for row in genres if row.genre.lower() == picked.lower()),
            picked,
        )
        artist_rows = await self._fetch_all(genre_affinity_artists(canonical))
        if not artist_rows:
            return GenreExplore(
                genre=canonical,
                genres=genres,
                exclusion=exclusion,
                query=PLAYLIST_QUERY_NAME,
                empty_reason=missing_genre_reason(canonical),
                limit=size,
            )

        artists = affine_artists(artist_rows)
        top_artists = [
            GenreAffinityArtist(artist_id=a.artist_id, name=a.name, plays=a.plays)
            for a in artists
        ]
        candidate_rows = await self._fetch_all(genre_playlist_candidates(canonical))
        rows = build_playlist(artists, candidates_from_rows(candidate_rows), size)
        playlist = [
            GenrePlaylistTrack(
                track_id=row.track_id,
                name=row.name,
                artist_name=row.artist_name,
                artist_id=row.artist_id,
                spotify_id=spotify_track_id(row.spotify_uri),
                spotify_uri=row.spotify_uri,
                duration_ms=row.duration_ms,
                artist_plays=row.artist_plays,
                track_plays=row.track_plays,
                why=row.why,
            )
            for row in rows
        ]
        return GenreExplore(
            genre=canonical,
            genres=genres,
            top_artists=top_artists,
            playlist=playlist,
            exclusion=exclusion,
            query=PLAYLIST_QUERY_NAME,
            empty_reason=(
                None
                if playlist
                else (
                    f"{canonical!r} has plays in this library but no track of its "
                    "artists is held locally, so there is nothing to build a "
                    "playlist from."
                )
            ),
            limit=size,
        )

    async def _genre_menu(self, genre_limit: int = DEFAULT_GENRE_LIMIT) -> list[Any]:
        """The genre list with the owner's plays — cached under one fixed key.

        The whole history is scanned once per key, and the key does not depend
        on the request, so the second reader of the page pays nothing.  The
        cache is invalidated the way every other cached query is (the process's
        TTL), which is the same window the dashboard's numbers live in.
        """
        key = self._cache_key("genre_menu", limit=int(genre_limit))
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached
        rows = await self._fetch_all(genre_play_counts(limit=genre_limit))
        menu = [
            GenrePlayCount(
                genre=row["genre"],
                plays=self._coerce_int(row["plays"]),
                hours=round(self._coerce_float(row["hours"]), 2),
                artists=self._coerce_int(row["artists"]),
            )
            for row in rows
        ]
        global_query_cache.set(key, menu)
        return menu

    async def _genre_exclusion(self, min_plays: int | None = None) -> GenreExclusion:
        """KI-011's genres exclusion count — cached under one fixed key.

        The floor is ``GENRE_MIN_PLAYS_DEFAULT``, the same default F-13's
        ``GenreProvenanceService`` counts at, so the number the screen shows and
        the number the issue records are the same measurement.
        """
        floor = GENRE_MIN_PLAYS_DEFAULT if min_plays is None else int(min_plays)
        key = self._cache_key("genre_exclusion", min_plays=floor)
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached
        row = await self._fetch_one(genreless_played_artists(floor))
        exclusion = GenreExclusion(
            genreless_artists=self._coerce_int((row or {}).get("genreless_artists")),
            played_artists=self._coerce_int((row or {}).get("played_artists")),
            min_plays=floor,
        )
        global_query_cache.set(key, exclusion)
        return exclusion

    # ── E-5 · Discover unknown ─────────────────────────────────────────────

    async def unknown_artist_picks(
        self, query: str | None = None, *, limit: int = DEFAULT_ARTIST_LIMIT
    ) -> list[UnknownArtistChoice]:
        """E-5's picker: the artists we hold material for, with their unheard share.

        One read (``unknown_artists``), and each row carries how many of the
        artist's tracks have never been played, so the picker states in advance
        whether a tap opens anything.  Not cached: the key space is one entry per
        search term, and the name lookup is the same unbounded one E-9 refuses to
        cache.
        """
        size = artist_limit_value(limit)
        rows = await self._fetch_all(unknown_artists(query=query, limit=size))
        return [
            UnknownArtistChoice(
                artist_id=self._coerce_int(row["artist_id"]),
                name=row["name"],
                genres=_artist_genres(row["genres"]),
                tracks=self._coerce_int(row["tracks"]),
                albums=self._coerce_int(row["albums"]),
                unplayed=self._coerce_int(row["unplayed_tracks"]),
                plays=self._coerce_int(row["plays"]),
            )
            for row in rows
        ]

    async def unknown_tracks(
        self, artist_id: int, *, limit: int = DEFAULT_LIMIT
    ) -> UnknownTracks | None:
        """E-5's ranked list: one artist's never-played tracks, closest to taste first.

        ``None`` means "there is no such artist" and only that — the page answers
        404, exactly as E-3's discography and C-5's track page do.  An artist we
        hold no track for still returns a row (``catalogue_tracks = 0``) and the
        surface says *that*; the three absences that leave ``rows == []`` are
        stated in ``empty_reason`` rather than conflated, and a read that failed
        raises instead (the page renders its degraded state).

        Two reads: the header (the counts the states are named from) and the
        ranked statement, whose own CTE builds the taste centroid.  The centroid's
        *evidence* is read separately and cached under one fixed key, because it
        is the same for every artist and the header cannot supply it when the list
        is empty.
        """
        size = limit_value(limit)
        header = await self._fetch_one(unknown_artist_header(artist_id))
        if header is None:
            return None
        centroid = await self._taste_centroid()
        rows = await self._fetch_all(unknown_artist_tracks(artist_id, limit=size))
        play_weight = centroid.play_weight
        ranked = [
            UnknownRow(
                track_id=self._coerce_int(row["track_id"]),
                name=row["name"],
                artist_id=self._coerce_int(header["artist_id"]),
                artist_name=header["name"],
                album_id=(
                    None
                    if row["album_id"] is None
                    else self._coerce_int(row["album_id"])
                ),
                album_name=row["album_name"],
                spotify_uri=row["spotify_uri"],
                duration_ms=(
                    None
                    if row["duration_ms"] is None
                    else self._coerce_int(row["duration_ms"])
                ),
                similarity=self._coerce_float(row["similarity"]),
                energy=row["energy"],
                valence=row["valence"],
                danceability=row["danceability"],
                instrumentalness=row["instrumentalness"],
                tempo=row["tempo"],
                play_weight=play_weight,
            )
            for row in rows
        ]
        tracks = self._coerce_int(header["tracks"])
        played = self._coerce_int(header["played_tracks"])
        unplayed = self._coerce_int(header["unplayed_tracks"])
        rankable = self._coerce_int(header["unplayed_with_features"])
        return UnknownTracks(
            artist_id=self._coerce_int(header["artist_id"]),
            artist_name=header["name"],
            genres=_artist_genres(header["genres"]),
            spotify_id=spotify_track_id(header["spotify_uri"]) or header["spotify_id"],
            catalogue_tracks=tracks,
            catalogue_albums=self._coerce_int(header["albums"]),
            played_tracks=played,
            unplayed_tracks=unplayed,
            unplayed_with_features=rankable,
            plays=self._coerce_int(header["plays"]),
            taste_plays=play_weight,
            rows=[
                UnknownTrackRow(
                    track_id=row.track_id,
                    name=row.name,
                    artist_name=row.artist_name,
                    artist_id=row.artist_id,
                    album_id=row.album_id,
                    album_name=row.album_name,
                    spotify_id=spotify_track_id(row.spotify_uri),
                    spotify_uri=row.spotify_uri,
                    duration_ms=row.duration_ms,
                    similarity=row.similarity,
                    energy=row.energy,
                    valence=row.valence,
                    danceability=row.danceability,
                    instrumentalness=row.instrumentalness,
                    tempo=row.tempo,
                    why=row.why,
                )
                for row in ranked
            ],
            query=UNKNOWN_QUERY_NAME,
            empty_reason=(
                None
                if ranked
                else empty_reason(
                    centroid=centroid,
                    artist_name=header["name"],
                    tracks=tracks,
                    unplayed=unplayed,
                    unplayed_with_features=rankable,
                )
            ),
            limit=size,
        )

    async def unknown_ranking_sentence(self, tracks: UnknownTracks) -> str:
        """The ranking's own sentence, written from the finished rows (E-5).

        A thin wrapper so the page does not re-derive the rows it was handed: the
        sentence names the cosine range the statement returned and the sample the
        centroid is the mean of.
        """
        return ranking_sentence(
            [
                UnknownRow(
                    track_id=row.track_id,
                    name=row.name,
                    artist_id=row.artist_id,
                    artist_name=row.artist_name,
                    similarity=row.similarity,
                    play_weight=tracks.taste_plays,
                )
                for row in tracks.rows
            ],
            TasteCentroid(
                play_weight=tracks.taste_plays, has_vector=tracks.taste_plays > 0
            ),
        )

    async def _taste_centroid(self) -> TasteCentroid:
        """The owner's taste vector's evidence — cached under one fixed key.

        The centroid scans the whole history (measured 2026-09-29 at ~300 ms on
        the campaign's read-only proxy) and does not depend on the request, so the
        second reader of the page pays nothing.  The cache is invalidated the way
        every other cached query is (the process's TTL).
        """
        key = self._cache_key("taste_centroid")
        cached = global_query_cache.get(key)
        if cached is not None:
            return cached
        row = await self._fetch_one(taste_centroid())
        centroid = TasteCentroid(
            play_weight=self._coerce_int((row or {}).get("play_weight")),
            has_vector=bool((row or {}).get("has_vector")),
        )
        global_query_cache.set(key, centroid)
        return centroid
