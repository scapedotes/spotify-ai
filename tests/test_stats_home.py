"""C-2 · the period-aware stats home, measured rather than asserted.

The roadmap caveat is the subject: ``artist_affinity`` is a *global rolling*
matview with no period dimension, so it cannot answer any window.  The stats home
therefore reads three queries that each name their own window in SQL, and this
suite pins the three claims C-2 is accepted on:

1. each of the five periods is answered by SQL that names its window, and the
   window travels *on the row* (``period_days``) — so a "7d" heading can never sit
   over a number counted over 30 days;
2. the number of bars the templates render equals the number of rows the query
   returned, for each of the three lists (no private slice, no row dropped);
3. the collapse state of the three panels persists, and the stats home's window
   label comes from the period table rather than being re-derived.

The bar-count claim is exercised all the way through ``AnalyticsService``: the
service is handed a session whose rows carry the window the query bound, and the
HTML it produces is counted.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from spotify_ai.analytics.schemas import (
    GenreDistribution,
    TopArtistResponse,
    TopTrackResponse,
)
from spotify_ai.analytics.service import AnalyticsService
from spotify_ai.db.queries import (
    get_genre_distribution,
    get_top_artists,
    get_top_tracks,
)
from spotify_ai.services.period import PERIODS
from spotify_ai.web.pages import _jinja_env

FIVE = tuple(PERIODS)


# ---------------------------------------------------------------------------
# 1. The window is named in the SQL, for every period
# ---------------------------------------------------------------------------

QUERY_FACTORIES = {
    "top_artists": lambda days: get_top_artists(period_days=days, limit=20),
    "top_tracks": lambda days: get_top_tracks(period_days=days, limit=20),
    "genres": lambda days: get_genre_distribution(period_days=days),
}

WINDOW_PREDICATE = "INTERVAL '1' DAY * :period_days"
WINDOW_COLUMN = ":period_days AS period_days"


class TestEveryPeriodNamesItsWindow:
    @pytest.mark.parametrize("name", sorted(QUERY_FACTORIES))
    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_the_where_clause_names_the_window(self, name: str, period: Any) -> None:
        sql = str(QUERY_FACTORIES[name](period.days))
        assert WINDOW_PREDICATE in sql, f"{name} does not name its window"

    @pytest.mark.parametrize("name", sorted(QUERY_FACTORIES))
    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_the_row_carries_the_window(self, name: str, period: Any) -> None:
        """The window is selected, not merely filtered on — the row states it."""
        stmt = QUERY_FACTORIES[name](period.days)
        assert WINDOW_COLUMN in str(stmt), f"{name} does not carry period_days"
        assert stmt.compile().params["period_days"] == period.days

    @pytest.mark.parametrize("name", sorted(QUERY_FACTORIES))
    def test_each_period_binds_a_different_window(self, name: str) -> None:
        """Five periods are five windows — not one query with five labels."""
        bound = {
            QUERY_FACTORIES[name](p.days).compile().params["period_days"] for p in FIVE
        }
        assert bound == {p.days for p in FIVE}

    @pytest.mark.parametrize("name", sorted(QUERY_FACTORIES))
    def test_no_period_query_reads_the_wall_clock(self, name: str) -> None:
        """The dataset stops in the past: a NOW() window answers with nothing.

        The genre query did exactly that, so its chart could disagree with the
        period beside it (KI-006).
        """
        sql = str(QUERY_FACTORIES[name](30))
        assert "NOW()" not in sql
        assert "CURRENT_DATE" not in sql
        assert "CURRENT_TIMESTAMP" not in sql


# ---------------------------------------------------------------------------
# 2. Rendered bars == query rows, per list
# ---------------------------------------------------------------------------


class _Result:
    """The slice of a SQLAlchemy result ``AnalyticsService._fetch_all`` touches."""

    def __init__(self, columns: list[str], rows: list[tuple]) -> None:
        self._columns = columns
        self._rows = rows

    def fetchall(self) -> list[tuple]:
        return list(self._rows)

    def keys(self) -> list[str]:
        return list(self._columns)


class _WindowedSession:
    """Answers each statement with rows that carry the window it bound.

    This is the contract the real SQL implements with ``:period_days AS
    period_days``: the window a query counted over is on the rows it returns.
    """

    def __init__(self, counts: dict[str, int]) -> None:
        self.counts = counts
        self.statements: list[str] = []

    @staticmethod
    def _which(sql: str) -> str:
        # The artist query also mentions `jsonb_array_elements_text(a.genres)`
        # (its genre_hint subquery), so route on a column only one query selects.
        if "AS artist_name" in sql:
            return "tracks"
        if "AS genre_hint" in sql:
            return "artists"
        return "genres"

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = str(stmt)
        self.statements.append(sql)
        # The window comes off the statement, the way the real row gets it from
        # `:period_days AS period_days` — not from a runtime parameter.
        days = stmt.compile().params["period_days"]
        kind = self._which(sql)
        rows = []
        for i in range(self.counts[kind]):
            if kind == "genres":
                rows.append((f"genre-{i}", 1000 - i, float(1000 - i) / 3600000.0, days))
            elif kind == "tracks":
                rows.append((f"track-{i}", f"artist-{i}", round(100 - i), 4.0, days))
            else:
                rows.append((f"artist-{i}", 100 - i, 4.0, "rock", days))
        return _Result(
            {
                "artists": ["name", "plays", "hours", "genre_hint", "period_days"],
                "tracks": ["name", "artist_name", "plays", "hours", "period_days"],
                "genres": ["genre", "plays", "hours", "period_days"],
            }[kind],
            rows,
        )

    def reset(self) -> None:
        self.statements.clear()


def _service(counts: dict[str, int]) -> tuple[AnalyticsService, _WindowedSession]:
    """A service over a session whose rows carry the window the query bound."""
    rows = _WindowedSession(dict(counts))
    session = AsyncMock(spec=AsyncSession)
    session.execute = AsyncMock(side_effect=rows.execute)
    return AnalyticsService(session), rows


def _render(name: str, **context: Any) -> str:
    return _jinja_env.get_template(name).render(**context)


@pytest.fixture(autouse=True)
def _cold_cache() -> Any:
    """Each claim is measured against its own queries, not a warm cache."""
    from spotify_ai.analytics.cache import global_query_cache

    global_query_cache.clear()
    yield
    global_query_cache.clear()


def _count(html: str, needle: str) -> int:
    return html.count(needle)


class TestRenderedBarsEqualQueryRows:
    """The rendered bar count is the query's row count, for all three lists."""

    COUNTS = {"artists": 7, "tracks": 3, "genres": 11}

    def _home_and_html(self, period: Any) -> tuple[Any, str]:
        service, _ = _service(self.COUNTS)
        home = asyncio.run(service.stats_home(period_days=period.days, limit=7))
        html = _render("partials/_stats_home.html", stats_home=home)
        return home, html

    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_each_list_renders_one_bar_per_row(self, period: Any) -> None:
        home, html = self._home_and_html(period)
        assert _count(html, 'data-ranked-list="artists"') == 1
        # Tracks share the .ranked-bar class with artists, so count each list in
        # its own panel rather than once over the whole block.
        artists_panel = html.split('data-ranked-list="artists"', 1)[1].split(
            "</ol>", 1
        )[0]
        tracks_panel = html.split('data-ranked-list="tracks"', 1)[1].split("</ol>", 1)[
            0
        ]
        assert artists_panel.count('class="ranked-bar"') == len(home.top_artists)
        assert tracks_panel.count('class="ranked-bar"') == len(home.top_tracks)
        assert html.count('class="genre-bar-fill"') == len(home.top_genres)
        assert len(home.top_artists) != len(home.top_tracks)  # a coincidence can't pass

    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_the_row_count_is_the_query_row_count(self, period: Any) -> None:
        home, _ = self._home_and_html(period)
        assert len(home.top_artists) == self.COUNTS["artists"]
        assert len(home.top_tracks) == self.COUNTS["tracks"]
        assert len(home.top_genres) == self.COUNTS["genres"]
        assert len(home.top_artists) != len(home.top_tracks)  # a coincidence can't pass

    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_bars_are_plays_over_the_rendered_max(self, period: Any) -> None:
        home, html = self._home_and_html(period)
        widths = [
            line.split('style="width: ', 1)[1].split("%", 1)[0]
            for line in html.splitlines()
            if 'style="width:' in line
        ]
        assert widths, "no bars rendered"
        assert widths[0] == "100.0"
        peak = max(a.plays for a in home.top_artists)
        expected = round(home.top_artists[1].plays / peak * 100, 1)
        assert widths[1] == str(expected)


class TestTheWindowTravelsIntoThePayload:
    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_the_payload_window_is_the_one_the_query_names(self, period: Any) -> None:
        """The stats home states the window its SQL names, not the caller's word."""
        service, _ = _service({"artists": 2, "tracks": 2, "genres": 2})
        home = asyncio.run(service.stats_home(period_days=period.days, limit=2))
        assert home.period_days == period.days
        assert (
            home.period_days
            == get_top_artists(period_days=period.days, limit=2)
            .compile()
            .params["period_days"]
        )

    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_the_rendered_block_states_its_window(self, period: Any) -> None:
        service, _ = _service({"artists": 2, "tracks": 2, "genres": 2})
        home = asyncio.run(service.stats_home(period_days=period.days, limit=2))
        html = _render("partials/_stats_home.html", stats_home=home)
        assert f'data-period-days="{period.days}"' in html
        assert period.label in html

    @pytest.mark.parametrize(
        "partial, var",
        [
            ("partials/_top_artists.html", "artists"),
            ("partials/_top_tracks.html", "tracks"),
            ("partials/_genres.html", "genres"),
        ],
    )
    def test_a_fragment_states_the_page_s_resolved_window(
        self, partial: str, var: str
    ) -> None:
        """The fragment routes already pass the resolved period into the partial.

        A widget loaded on its own must therefore say which window it counted over,
        so a fragment can never sit under a heading claiming another window.
        """
        row = {
            "artists": [TopArtistResponse(name="a", plays=1, hours=1.0)],
            "tracks": [TopTrackResponse(name="t", artist_name="a", plays=1, hours=1.0)],
            "genres": [GenreDistribution(genre="g", plays=1, percentage=1.0)],
        }[var]
        html = _render(
            partial, **{var: row}, period=90, period_slug="90d", period_label="90 days"
        )
        assert 'data-period-days="90"' in html
        # The human label travels from the period table, not from a second list here.
        assert 'data-period-label="90 days"' in html


class TestTheLabelComesFromTheTable:
    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_each_period_gets_its_own_documented_label(self, period: Any) -> None:
        service, _ = _service({"artists": 1, "tracks": 1, "genres": 1})
        home = asyncio.run(service.stats_home(period_days=period.days, limit=1))
        assert home.period_label == period.label

    def test_the_three_lists_can_share_a_list_cache(self) -> None:
        """A widget and the stats home asking for the same list pay once."""
        service, session = _service({"artists": 4, "tracks": 4, "genres": 4})
        asyncio.run(service.top_artists(period_days=30, limit=4))
        # stats_home asks for the same window/limit, so only the other two lists run.
        asyncio.run(service.stats_home(period_days=30, limit=4))
        artist_queries = [s for s in session.statements if "genre_hint" in s]
        assert len(artist_queries) == 1


# ---------------------------------------------------------------------------
# 3. The collapsible panels and their persistence hook
# ---------------------------------------------------------------------------


class TestThePanelsAreCollapsible:
    def _html(self) -> str:
        service, _ = _service({"artists": 2, "tracks": 2, "genres": 2})
        home = asyncio.run(service.stats_home(period_days=30, limit=2))
        return _render("partials/_stats_home.html", stats_home=home)

    def test_there_are_three_panels_named_for_the_three_lists(self) -> None:
        html = self._html()
        for panel in ("artists", "tracks", "genres"):
            assert f'data-stats-panel="{panel}"' in html
        assert html.count("<details") == 3

    def test_every_panel_has_a_summary_so_it_can_collapse(self) -> None:
        html = self._html()
        assert html.count("<summary") == 3
        for title in ("Top artists", "Top songs", "Top genres"):
            assert title in html

    def test_the_collapse_choice_is_persisted(self) -> None:
        """Closing a panel writes it to storage; reloading reads it back."""
        html = self._html()
        assert "localStorage" in html
        assert "stats-home:collapsed" in html
        assert "panel.open = !state[name]" in html  # restored on the next load


# ---------------------------------------------------------------------------
# 4. The page can render the stats home server-side (the route contract)
# ---------------------------------------------------------------------------


class TestThePageRendersItServerSide:
    """``/insights`` needs only to hand the section the payload and the period.

    Until ``page_insights`` resolves a period and builds ``stats_home``, the panel
    bodies load themselves from the period-aware fragment routes.  This pins the
    contract for the server-rendered path so the route change is a three-line
    wiring job and not a redesign: with ``stats_home`` + the period context in the
    template context, the three panels carry real rows immediately and no panel
    asks for a fragment.
    """

    def _page(self, period: Any) -> str:
        from types import SimpleNamespace

        from spotify_ai.analytics.schemas import (
            InsightsSummary,
            TotalStats,
        )

        service, _ = _service({"artists": 4, "tracks": 2, "genres": 3})
        home = asyncio.run(service.stats_home(period_days=period.days, limit=4))
        data = InsightsSummary(
            total_stats=TotalStats(
                total_plays=0,
                total_hours=0.0,
                timespan_years=0.0,
                unique_artists=0,
                unique_tracks=0,
                avg_daily_plays=0.0,
            ),
            monthly_trend=[],
            day_of_week=[],
            platform_breakdown=[],
            overall_skip_rate=None,
            top_artists_all_time=[],
            top_tracks_all_time=[],
        )
        return _render(
            "insights.html",
            data=data,
            stats_home=home,
            db_offline=False,
            period=period.days,
            period_slug=period.slug,
            period_label=period.label,
            request=SimpleNamespace(
                url=SimpleNamespace(path="/insights"),
                query_params={"period": period.slug},
                cookies={},
                app=SimpleNamespace(
                    state=SimpleNamespace(queue_playback_enabled=False)
                ),
            ),
        )

    @pytest.mark.parametrize("period", FIVE, ids=lambda p: p.slug)
    def test_the_panels_carry_rows_without_a_fragment_fetch(self, period: Any) -> None:
        html = self._page(period)
        section = html.split('id="stats-home"', 1)[1]
        # No fallback fetch while the server has the data.
        assert 'hx-get="/dashboard/top-artists' not in section
        assert 'hx-get="/dashboard/top-tracks' not in section
        assert 'hx-get="/dashboard/genres' not in section
        artists_panel = section.split('data-ranked-list="artists"', 1)[1].split(
            "</ol>", 1
        )[0]
        assert artists_panel.count('class="ranked-bar"') == 4
        assert section.count('class="genre-bar-fill"') == 3
        assert f'data-period-days="{period.days}"' in section
        assert period.label in section


class TestDashboardBentoAndCountUp:
    def test_stats_bar_bento_grid_structure(self) -> None:
        """The 5 KPI metrics render as a hero card + 4 bento grid tiles with count-up hooks."""
        from spotify_ai.analytics.schemas import TotalStats

        stats = TotalStats(
            total_plays=5432,
            total_hours=123.4,
            unique_tracks=321,
            unique_artists=87,
            timespan_years=3.5,
            avg_daily_plays=15.2,
        )
        html = _jinja_env.get_template("partials/_stats_bar.html").render(
            stats=stats,
            period_label="30 days",
            refreshed_at="2026-11-10T22:00:00Z",
            refreshed_display="22:00",
            data_generation="rev-1",
            db_offline=False,
        )
        assert 'class="stats-bar bento"' in html
        assert 'class="bento-hero stat-hero"' in html
        assert 'class="bento-grid"' in html
        assert 'id="stat-total-plays"' in html
        assert 'id="stat-total-hours"' in html
        assert 'id="stat-unique-artists"' in html
        assert 'id="stat-years"' in html
        assert 'id="stat-unique-tracks"' in html
        # Exactly 5 KPI stat-value elements with count-up hooks
        assert html.count('class="stat-tile-value stat-value"') == 5

    def test_dashboard_count_up_script_present(self) -> None:
        """The dashboard template includes count-up animation logic with requestAnimationFrame."""
        from types import SimpleNamespace

        dummy_data = SimpleNamespace(
            top_artists=[],
            top_tracks=[],
            platform_breakdown=[],
        )
        html = _jinja_env.get_template("dashboard.html").render(
            user=None,
            data=dummy_data,
            db_offline=False,
            period_slug="30d",
            period_label="30 days",
            refreshed_at="2026-11-10T22:00:00Z",
            refreshed_display="22:00",
            data_generation="rev-1",
            now_playing_poll=10,
            enrichment_state="pending",
            enrichment_ready=False,
            request=SimpleNamespace(
                url=SimpleNamespace(path="/"),
                query_params={},
                cookies={},
                app=SimpleNamespace(
                    state=SimpleNamespace(queue_playback_enabled=False)
                ),
            ),
        )
        assert "function animateCountUp" in html
        assert "function setupCountUp" in html
        assert "requestAnimationFrame" in html
