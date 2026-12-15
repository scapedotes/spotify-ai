"""Tests for the server-rendered page layer (Jinja2 + HTMX).

The pages are backed by ``AnalyticsService``, which is injected through
``pages.get_service``; these tests override that dependency with a stub so the
whole suite runs without a database, exactly like ``test_analytics_routes.py``.
"""

from datetime import date
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.analytics.provenance import build_daily_series
from spotify_ai.analytics.schemas import (
    DailyTrend,
    DashboardSummary,
    GenreDistribution,
    HourlyPattern,
    InsightsSummary,
    ListeningStreak,
    MonthlyTrend,
    PlatformUsageItem,
    TopArtistResponse,
    TopTrackResponse,
    TotalStats,
)
from spotify_ai.web import pages

TOTAL_STATS = TotalStats(
    total_plays=1234,
    total_hours=56.75,
    timespan_years=2.5,
    unique_artists=99,
    unique_tracks=321,
    avg_daily_plays=3.4,
)
TOP_ARTIST = TopArtistResponse(
    name="DJ Roxx", plays=189, hours=9.5, genre_hint="eurodance"
)
TOP_TRACK = TopTrackResponse(
    name="Roof Garden", artist_name="DJ Roxx", plays=42, hours=1.2
)
GENRE = GenreDistribution(genre="eurodance", plays=400, percentage=32.5)
PLATFORM = PlatformUsageItem(platform="android", plays=800, hours=40.0)
HOUR = HourlyPattern(hour=17, plays=250, avg_duration_seconds=201.5)
TREND = [
    DailyTrend(date=date(2010, 12, 7), plays=100, hours=4.0, skip_rate=None),
    DailyTrend(date=date(2010, 12, 8), plays=200, hours=8.0, skip_rate=None),
    DailyTrend(date=date(2010, 12, 9), plays=745, hours=30.0, skip_rate=None),
]
STREAK = ListeningStreak(
    current_streak_days=3,
    longest_streak_days=9,
    streak_start=date(2010, 12, 7),
    streak_end=date(2010, 12, 9),
)
#: C-13 · the daily trend the page layer now asks for: the same three fixture rows
#: laid over their window (which holds no further days), so the chart is the query.
TREND_SERIES = build_daily_series(
    [(row.date, row.plays, row.hours) for row in TREND],
    window_start=TREND[0].date,
    window_end=TREND[-1].date,
    period_days=len(TREND),
    period_label=f"{len(TREND)} days",
)
MONTH = MonthlyTrend(
    year_month="2010-12", month_start=date(2010, 12, 1), plays=1045, hours=42.0
)


class StubService:
    """Stand-in for ``AnalyticsService`` returning fixed fixtures."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        # Periods the page layer asked for, per method. A page that drops the
        # user's period silently falls back to the service default; recording
        # the arguments is the only way to see that from a rendered response.
        self.periods: dict[str, list[int]] = {}

    def _record(self, method: str, period_days: int) -> None:
        self.periods.setdefault(method, []).append(period_days)

    def _maybe_fail(self) -> None:
        if self.fail:
            raise RuntimeError("analytics backend unavailable")

    async def dashboard_summary(self) -> DashboardSummary:
        self._maybe_fail()
        return DashboardSummary(
            top_artists=[TOP_ARTIST],
            top_tracks=[TOP_TRACK],
            total_stats=TOTAL_STATS,
            hourly_patterns=[HOUR],
            platform_breakdown=[PLATFORM],
            recent_trend=TREND,
        )

    async def insights_summary(self) -> InsightsSummary:
        self._maybe_fail()
        return InsightsSummary(
            total_stats=TOTAL_STATS,
            monthly_trend=[MONTH],
            day_of_week=[],
            platform_breakdown=[PLATFORM],
            overall_skip_rate=0.25,
            top_artists_all_time=[TOP_ARTIST],
            top_tracks_all_time=[TOP_TRACK],
        )

    async def total_stats(self) -> TotalStats:
        self._maybe_fail()
        return TOTAL_STATS

    async def period_totals(self, period_days: int = 30) -> TotalStats:
        """The KPI row is windowed now, so the double answers for the window."""
        self._maybe_fail()
        self._record("period_totals", period_days)
        return TOTAL_STATS

    async def top_artists(self, *, period_days: int = 30, limit: int = 10) -> list[Any]:
        self._maybe_fail()
        self._record("top_artists", period_days)
        return [TOP_ARTIST]

    async def top_tracks(self, *, period_days: int = 30, limit: int = 10) -> list[Any]:
        self._maybe_fail()
        self._record("top_tracks", period_days)
        return [TOP_TRACK]

    async def genre_distribution(self, *, period_days: int = 30) -> list[Any]:
        self._maybe_fail()
        self._record("genre_distribution", period_days)
        return [GENRE]

    async def platform_breakdown(self) -> list[Any]:
        self._maybe_fail()
        return [PLATFORM]

    async def hourly_patterns(self) -> list[Any]:
        self._maybe_fail()
        return [HOUR]

    async def daily_trend(self, *, days: int = 30) -> list[Any]:
        self._maybe_fail()
        return TREND

    async def daily_trend_series(self, *, days: int = 30, **_: Any) -> Any:
        """C-13 · what the daily-trend route and the explorer's line chart ask for."""
        self._maybe_fail()
        return TREND_SERIES

    async def streak(self, *, period_days: int = 365) -> ListeningStreak:
        self._maybe_fail()
        return STREAK

    async def listening_clock(self) -> Any:
        """C-7's clock widget; None is ``_safe``'s own fallback and renders empty."""
        self._maybe_fail()
        return None

    async def tempo_breakdown(self, *, period_days: int = 30) -> Any:
        """C-8's tempo widget; None is ``_safe``'s own fallback and renders empty."""
        self._maybe_fail()
        return None


def build_client(
    service: StubService | None = None, *, db_available: bool = True
) -> TestClient:
    """Minimal app carrying only the pages router, with the service stubbed."""
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: service or StubService()
    return TestClient(app, raise_server_exceptions=False)


PAGES = [
    ("/", "Chat — Spotify AI Analytics"),
    ("/dashboard", "Dashboard — Spotify AI Analytics"),
    ("/chat", "Chat — Spotify AI Analytics"),
    ("/insights", "Insights — Spotify AI Analytics"),
    ("/recommend", "Recommendations — Spotify AI Analytics"),
    ("/memory", "Memory & Learning Journal — Spotify AI Analytics"),
    ("/explore", "Explore — Spotify AI Analytics"),
    ("/visualizer", "Audio Visualizer — Spotify AI Analytics"),
    ("/cultural", "Cultural Discovery & Charts — Spotify AI Analytics"),
    ("/compatibility", "Taste Compatibility & AI Blend — Spotify AI Analytics"),
    ("/quiz", "Vibe Quiz & Personality Profiler — Spotify AI Analytics"),
    ("/system-status", "System Observability & Health — Spotify AI Analytics"),
    ("/jobs", "Job history — Spotify AI Analytics"),
]


class TestPagesRender:
    """Every page in the sidebar must be served, with the shared shell."""

    @pytest.mark.parametrize(("path", "title"), PAGES)
    def test_page_returns_html_with_title(
        self, client: TestClient, path: str, title: str
    ) -> None:
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers["content-type"].startswith("text/html"), path
        assert title in response.text, path
        # The base template's navigation is present on every page.
        assert response.text.count("sidebar-link") >= 10, path

    def test_dashboard_renders_live_totals(self, client: TestClient) -> None:
        """Totals are formatted from TotalStats, not left blank."""
        body = client.get("/dashboard").text
        assert "1,234" in body  # total_plays
        assert "56.8" in body  # total_hours
        assert "2.5" in body  # timespan_years
        assert "DJ Roxx" in body  # top artist name
        assert "Roof Garden" in body  # top track name

    def test_insights_renders_monthly_trend(self, client: TestClient) -> None:
        body = client.get("/insights").text
        assert "Monthly Listening Trend" in body
        assert "1,045" in body  # monthly total below the chart


@pytest.fixture()
def client() -> TestClient:
    return build_client()


class TestDashboardFragments:
    """The HTMX fragments the dashboard swaps in must render standalone."""

    def test_stats_bar(self, client: TestClient) -> None:
        body = client.get("/dashboard/stats-bar").text
        assert "1,234" in body
        assert "Total Plays" in body

    def test_streak(self, client: TestClient) -> None:
        body = client.get("/dashboard/streak").text
        assert "Listening Streak" in body
        assert "Longest streak" in body

    def test_top_artists_lists_ranked_artist(self, client: TestClient) -> None:
        body = client.get("/dashboard/top-artists?period=30").text
        assert "DJ Roxx" in body
        assert "189 plays" in body

    def test_top_tracks_lists_ranked_track(self, client: TestClient) -> None:
        response = client.get("/dashboard/top-tracks?period=90")
        assert response.status_code == 200
        assert "Roof Garden" in response.text

    def test_genres(self, client: TestClient) -> None:
        response = client.get("/dashboard/genres?period=30")
        assert response.status_code == 200
        assert "eurodance" in response.text

    def test_genres_forwards_the_requested_period(self) -> None:
        """``?period=`` must reach the service, not fall back to its default.

        The fragment used to call ``genre_distribution`` with no argument while
        the URL carried the period, so ``?period=365`` rendered 30-day numbers
        and a quiet month made one genre look dominant.
        """
        service = StubService()
        build_client(service).get("/dashboard/genres?period=365")
        assert service.periods["genre_distribution"] == [365]

    def test_genres_defaults_to_thirty_days(self) -> None:
        service = StubService()
        build_client(service).get("/dashboard/genres")
        assert service.periods["genre_distribution"] == [30]

    def test_daily_trend_chart(self, client: TestClient) -> None:
        body = client.get("/dashboard/daily-trend?days=30").text
        assert "plays/day" in body
        assert "<svg" in body


class TestExploreChart:
    """Each chart type resolves its own series from the service."""

    def test_genre_panel_uses_the_page_period(self) -> None:
        """The genre list must follow the page's period, not the default.

        ``/explore`` defaults to a 365-day chart but asked the service for
        30 days of genres, so the panel sat nearly empty next to a full chart.
        """
        service = StubService()
        build_client(service).get("/explore?period=90")
        assert service.periods["genre_distribution"] == [90]

    def test_bar_charts_top_tracks(self, client: TestClient) -> None:
        response = client.get("/explore/chart?chart_type=bar&period=365")
        assert response.status_code == 200
        assert "Roof Garden" in response.text

    def test_line_charts_daily_trend(self, client: TestClient) -> None:
        response = client.get("/explore/chart?chart_type=line&period=365")
        assert response.status_code == 200
        assert "plays/day" in response.text

    def test_heatmap_charts_hourly_patterns(self, client: TestClient) -> None:
        response = client.get("/explore/chart?chart_type=heatmap&period=365")
        assert response.status_code == 200
        assert "heatmap-cell" in response.text

    def test_unknown_chart_type_is_rejected(self, client: TestClient) -> None:
        assert client.get("/explore/chart?chart_type=pie").status_code == 422

    def test_filter_params_are_accepted(self, client: TestClient) -> None:
        """The explorer's selects send these; they must not 422 the request."""
        response = client.get(
            "/explore/chart?chart_type=bar&period=30&artist=DJ+Roxx&genre=eurodance&platform=android"
        )
        assert response.status_code == 200
        assert "Roof Garden" in response.text

    def test_an_out_of_range_period_falls_back_instead_of_erroring(
        self, client: TestClient
    ) -> None:
        """C-1 replaced this contract: an unknown window resolves to the default and says so.

        There used to be a per-endpoint ``Query`` bound, which answered 422. The surfaces now share
        one table of five values, so a stale or hand-edited link renders a page with the default
        window (``period_fell_back`` is set in the context) rather than an error page.
        """
        for bad in ("99999", "0", "banana"):
            response = client.get(f"/explore/chart?chart_type=bar&period={bad}")
            assert response.status_code == 200, bad


class TestDegradedMode:
    """A dead database degrades the UI — it never 500s."""

    def test_pages_show_banner_when_database_unavailable(self) -> None:
        client = build_client(db_available=False)
        for path in ("/", "/insights"):
            response = client.get(path)
            assert response.status_code == 200, path
            assert "degraded-banner" in response.text, path

    def test_query_failures_render_empty_instead_of_500(self) -> None:
        client = build_client(StubService(fail=True))
        for path in (
            "/",
            "/insights",
            "/explore",
            "/dashboard/stats-bar",
            "/dashboard/streak",
        ):
            response = client.get(path)
            assert response.status_code == 200, path
        assert "No artist data available" in client.get("/dashboard/top-artists").text

    def test_streak_fragment_reports_offline(self) -> None:
        client = build_client(db_available=False)
        assert (
            "unavailable while the database is offline"
            in client.get("/dashboard/streak").text
        )
