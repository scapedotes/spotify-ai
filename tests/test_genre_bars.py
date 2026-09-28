"""C-4 · Genre bars with the period applied.

Roadmap acceptance:
"On the deployed app, changing the period changes the genre ranking;
a test asserts two periods return different orders when the data says they should"
"""

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from spotify_ai.analytics.schemas import GenreDistribution
from spotify_ai.db.queries import get_genre_distribution
from spotify_ai.web import pages


# ---------------------------------------------------------------------------
# Fixtures & Helpers
# ---------------------------------------------------------------------------


class StubAnalyticsService:
    def __init__(
        self, distributions: dict[int, list[GenreDistribution]] | None = None
    ) -> None:
        self.distributions = distributions or {}
        self.recorded_periods: list[int] = []

    async def genre_distribution(
        self, period_days: int = 30
    ) -> list[GenreDistribution]:
        self.recorded_periods.append(period_days)
        return self.distributions.get(
            period_days,
            [
                GenreDistribution(genre="rock", plays=100, percentage=50.0),
                GenreDistribution(genre="pop", plays=60, percentage=30.0),
                GenreDistribution(genre="jazz", plays=40, percentage=20.0),
            ],
        )


def build_app(service: Any = None, db_available: bool = True) -> TestClient:
    app = FastAPI()
    app.state.db_available = db_available
    app.state.session_settings = object()
    app.include_router(pages.router)
    app.dependency_overrides[pages.get_service] = lambda: (
        service or StubAnalyticsService()
    )
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(scope="module")
def live_engine() -> Any:
    """The real database, or skip when unreachable."""
    from spotify_ai.db.session import sync_engine

    try:
        with sync_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.skip(f"live database unreachable: {exc}")
    return sync_engine


# ---------------------------------------------------------------------------
# Unit Tests: Ranking Changes Across Periods
# ---------------------------------------------------------------------------


class TestGenreRankingChangesWithPeriodUnit:
    """Changing period requests different windows, altering the genre ranking."""

    def test_different_periods_return_different_rankings(self) -> None:
        """When listening behavior shifts across windows, rankings differ."""
        # 30-day window: recent obsession with emo / pop punk
        dist_30 = [
            GenreDistribution(genre="emo", plays=50, percentage=50.0),
            GenreDistribution(genre="pop punk", plays=30, percentage=30.0),
            GenreDistribution(genre="darkwave", plays=20, percentage=20.0),
        ]
        # 365-day window: year-long dominance of darkwave
        dist_365 = [
            GenreDistribution(genre="darkwave", plays=500, percentage=45.0),
            GenreDistribution(genre="post-punk", plays=350, percentage=31.5),
            GenreDistribution(genre="emo", plays=260, percentage=23.5),
        ]

        stub = StubAnalyticsService({30: dist_30, 365: dist_365})
        client = build_app(stub)

        resp_30 = client.get("/dashboard/genres?period=30d")
        assert resp_30.status_code == 200
        text_30 = resp_30.text

        resp_365 = client.get("/dashboard/genres?period=1y")
        assert resp_365.status_code == 200
        text_365 = resp_365.text

        # Extract ordered genre names from HTML
        import re

        names_30 = re.findall(r'<span class="genre-name">([^<]+)</span>', text_30)
        names_365 = re.findall(r'<span class="genre-name">([^<]+)</span>', text_365)

        assert names_30 == ["emo", "pop punk", "darkwave"]
        assert names_365 == ["darkwave", "post-punk", "emo"]
        assert names_30 != names_365, (
            "Rankings must differ when the underlying data differs"
        )


# ---------------------------------------------------------------------------
# HTML & Bar Rendering Tests
# ---------------------------------------------------------------------------


class TestGenreBarsRendering:
    """Genre bars render relative to peak, with counts, percentages, and data tags."""

    def test_bar_width_relative_to_peak(self) -> None:
        """Top genre has width 100%, next genres proportional to peak."""
        dist = [
            GenreDistribution(genre="electronic", plays=200, percentage=50.0),
            GenreDistribution(genre="ambient", plays=100, percentage=25.0),
            GenreDistribution(genre="drone", plays=50, percentage=12.5),
        ]
        stub = StubAnalyticsService({30: dist})
        client = build_app(stub)

        resp = client.get("/dashboard/genres?period=30d")
        assert resp.status_code == 200

        import re

        fills = re.findall(
            r'class="genre-bar-fill"[^>]*style="width:\s*([^%]+)%"', resp.text
        )
        assert len(fills) == 3
        assert float(fills[0]) == 100.0, "Top genre bar width must be 100%"
        assert float(fills[1]) == 50.0, "100 plays / 200 peak = 50%"
        assert float(fills[2]) == 25.0, "50 plays / 200 peak = 25%"

    def test_rendered_elements_contain_metrics_and_context(self) -> None:
        """Renders plays, percentages, and period data attributes."""
        dist = [
            GenreDistribution(genre="synthpop", plays=120, percentage=60.0),
        ]
        stub = StubAnalyticsService({90: dist})
        client = build_app(stub)

        resp = client.get("/dashboard/genres?period=90d")
        assert resp.status_code == 200
        body = resp.text

        assert 'data-period-days="90"' in body
        assert 'data-period-label="90 days"' in body
        assert "synthpop" in body
        assert "120 plays" in body
        assert "60.0%" in body

    def test_degraded_or_empty_genre_data(self) -> None:
        """An empty list is the *empty* state: the read answered, with nothing."""
        stub = StubAnalyticsService({30: []})
        client = build_app(stub)

        resp = client.get("/dashboard/genres?period=30d")
        assert resp.status_code == 200
        assert "No genre data available" in resp.text
        assert 'data-surface-state="empty"' in resp.text

    def test_offline_database_degrades_gracefully(self) -> None:
        """When the database is offline it is an *error*, not an empty library.

        B-4 split the two answers apart: "you have not listened to anything"
        and "we could not read" look the same in a list of rows but not in
        their consequences, so the fragment now names the database instead of
        claiming the owner's genre mix is empty.
        """
        client = build_app(db_available=False)
        resp = client.get("/dashboard/genres?period=30d")
        assert resp.status_code == 200
        assert 'data-surface-state="error"' in resp.text
        assert "database cannot be read" in resp.text
        assert "No genre data available" not in resp.text


# ---------------------------------------------------------------------------
# Live Database Integration Tests
# ---------------------------------------------------------------------------


@pytest.mark.live
class TestLiveDatabaseGenreRanking:
    """Verify on real data that changing period alters the actual genre ranking."""

    def _query_top_genres(
        self, engine: Any, period_days: int, limit: int = 5
    ) -> list[str]:
        stmt = get_genre_distribution(period_days=period_days)
        with engine.connect() as conn:
            rows = (
                conn.execute(stmt, {"period_days": period_days}).mappings().fetchall()
            )
        return [r["genre"] for r in rows[:limit]]

    def test_live_data_produces_different_rankings_between_periods(
        self, live_engine: Any
    ) -> None:
        """30d vs 365d vs all-time have distinct genre preferences."""
        top_30d = self._query_top_genres(live_engine, 30)
        top_1y = self._query_top_genres(live_engine, 365)
        top_all = self._query_top_genres(live_engine, 3650)

        assert len(top_30d) > 0, "Live DB returned no genres for 30d"
        assert len(top_1y) > 0, "Live DB returned no genres for 1y"
        assert len(top_all) > 0, "Live DB returned no genres for all-time"

        # On the actual listening history:
        # 30d leads with emo / pop punk
        # 1y leads with darkwave / cold wave
        # all-time leads with underground hip hop / cloud rap
        assert top_30d != top_1y, f"30d ({top_30d}) must differ from 1y ({top_1y})"
        assert top_30d != top_all, (
            f"30d ({top_30d}) must differ from all-time ({top_all})"
        )
        assert top_1y != top_all, f"1y ({top_1y}) must differ from all-time ({top_all})"

        # Verify #1 genres specifically differ
        assert top_30d[0] != top_1y[0], (
            f"Top genre 30d ({top_30d[0]}) vs 1y ({top_1y[0]})"
        )
        assert top_1y[0] != top_all[0], (
            f"Top genre 1y ({top_1y[0]}) vs all ({top_all[0]})"
        )
