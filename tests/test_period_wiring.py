"""C-1 wiring: every surface asks the period resolver, and none invents its own default.

The bug this pins: ``pages.py`` passed a hardcoded ``3650`` for "all time", a locally computed
window for one page, and a private ``Query`` default for each fragment - so one screen could show
two different windows at once and a fragment's default silently disagreed with its page's.

The data methods on the stub deliberately raise: every route reaches them through ``_safe``, which
degrades to an empty page, so the period a surface *chose* is still observable without a database.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.api import analytics_routes
from spotify_ai.services.period import DEFAULT_PERIOD, PERIODS, resolve_period
from spotify_ai.web import pages

SOURCE = Path(pages.__file__).read_text()


class PeriodRecorder:
    """Records which window each surface asked for, then fails - ``_safe`` degrades."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def _record(self, name: str, window: Any) -> Any:
        self.calls.append((name, window))
        msg = "degraded on purpose: _safe must catch this"
        raise RuntimeError(msg)

    async def dashboard_summary(self) -> Any:
        return self._record("dashboard_summary", None)

    async def insights_summary(self) -> Any:
        return self._record("insights_summary", None)

    async def top_artists(self, *, period_days: int, limit: int = 10) -> Any:
        return self._record("top_artists", period_days)

    async def top_tracks(self, *, period_days: int, limit: int = 10) -> Any:
        return self._record("top_tracks", period_days)

    async def genre_distribution(self, *, period_days: int) -> Any:
        return self._record("genre_distribution", period_days)

    async def daily_trend(self, *, days: int) -> Any:
        return self._record("daily_trend", days)

    async def hourly_patterns(self) -> Any:
        return self._record("hourly_patterns", None)

    async def platform_breakdown(self) -> Any:
        return self._record("platform_breakdown", None)


def client_and_recorder() -> tuple[TestClient, PeriodRecorder]:
    app = FastAPI()
    # True, because _safe skips the query entirely when the startup probe failed - and then no
    # surface would ever ask for a window and there would be nothing to assert.
    app.state.db_available = True
    app.include_router(pages.router)
    recorder = PeriodRecorder()
    app.dependency_overrides[pages.get_service] = lambda: recorder
    return TestClient(app), recorder


def window_for(calls: list[tuple[str, Any]], name: str) -> Any:
    windows = [w for n, w in calls if n == name]
    assert windows, f"{name} was never asked for a window"
    return windows[0]


class TestTheResolverIsTheOnlySource:
    def test_no_surface_declares_its_own_period_default(self) -> None:
        # Any private default is the bug: it lets a fragment disagree with its page.
        offenders = re.findall(r"period: int = Query\([^)]*\)", SOURCE)
        assert not offenders, offenders

    def test_the_raw_query_string_is_never_handed_to_a_query(self) -> None:
        """A helper may name its parameter ``period``; it must receive RESOLVED days.

        Behaviour is pinned for every value on every surface in the class below - this is the
        source-level counterpart: the explorer hands ``_chart_data`` the resolved day count, and
        that helper keeps an ``int`` annotation, so a string can never arrive there.
        """
        assert '_chart_data(request, service, chart_type, period_ctx["period"])' in SOURCE
        assert re.search(r"chart_type: str, period: int", SOURCE)

    def test_the_all_time_window_is_a_named_period_not_a_number(self) -> None:
        assert "resolve_period(\"all\")" in SOURCE

    def test_every_period_parameter_is_a_string(self) -> None:
        # Keep the URL spelling (a slug) accepted; the resolver owns the mapping to days.
        assert "period: str | None = Query(None)" in SOURCE


class TestEachOfTheFiveValuesReachesTheService:
    @pytest.mark.parametrize("period", PERIODS, ids=lambda p: p.slug)
    def test_the_explorer_honours_every_value(self, period: Any) -> None:
        client, recorder = client_and_recorder()
        response = client.get(f"/explore?period={period.slug}")
        assert response.status_code == 200
        assert window_for(recorder.calls, "genre_distribution") == period.days

    @pytest.mark.parametrize("period", PERIODS, ids=lambda p: p.slug)
    def test_a_day_count_means_the_same_as_its_slug(self, period: Any) -> None:
        client, recorder = client_and_recorder()
        client.get(f"/explore?period={period.days}")
        assert window_for(recorder.calls, "genre_distribution") == period.days

    @pytest.mark.parametrize("period", PERIODS, ids=lambda p: p.slug)
    def test_the_top_artists_fragment_honours_every_value(self, period: Any) -> None:
        client, recorder = client_and_recorder()
        client.get(f"/dashboard/top-artists?period={period.slug}")
        assert window_for(recorder.calls, "top_artists") == period.days

    @pytest.mark.parametrize("period", PERIODS, ids=lambda p: p.slug)
    def test_the_top_tracks_fragment_honours_every_value(self, period: Any) -> None:
        client, recorder = client_and_recorder()
        client.get(f"/dashboard/top-tracks?period={period.slug}")
        assert window_for(recorder.calls, "top_tracks") == period.days

    @pytest.mark.parametrize("period", PERIODS, ids=lambda p: p.slug)
    def test_the_genres_fragment_honours_every_value(self, period: Any) -> None:
        client, recorder = client_and_recorder()
        client.get(f"/dashboard/genres?period={period.slug}")
        assert window_for(recorder.calls, "genre_distribution") == period.days

    def test_two_surfaces_on_one_page_agree(self) -> None:
        """The original defect: one screen showing two windows at once."""
        client, recorder = client_and_recorder()
        client.get("/dashboard/top-artists?period=90d")
        client.get("/dashboard/genres?period=90d")
        assert window_for(recorder.calls, "top_artists") == 90
        assert window_for(recorder.calls, "genre_distribution") == 90


class TestFallbackIsVisibleAndSafe:
    def test_an_unknown_period_falls_back_to_the_default(self) -> None:
        client, recorder = client_and_recorder()
        response = client.get("/explore?period=banana")
        assert response.status_code == 200  # never a 500 for a bad query string
        assert window_for(recorder.calls, "genre_distribution") == DEFAULT_PERIOD.days

    def test_the_fallback_is_reported_to_the_caller(self) -> None:
        assert pages._period_context("banana")["period_fell_back"] is True
        assert "period_fell_back" not in pages._period_context("90d")
        assert "period_fell_back" not in pages._period_context(None)

    def test_an_absent_period_is_the_default_not_a_fallback(self) -> None:
        context = pages._period_context(None)
        assert context["period"] == DEFAULT_PERIOD.days
        assert "period_fell_back" not in context

    def test_the_context_carries_the_slug_and_label_for_a_link(self) -> None:
        context = pages._period_context("1y")
        assert context["period"] == 365
        assert context["period_slug"] == "1y"
        assert context["period_label"]

    @pytest.mark.parametrize("nonsense", ["0", "-90", "999999", "3.5", "%"])
    def test_nonsense_never_raises(self, nonsense: str) -> None:
        client, _ = client_and_recorder()
        assert client.get(f"/explore?period={nonsense}").status_code == 200


class TestTheJsonApiSharesTheOneTable:
    """The HTML surfaces are not special: the JSON API resolves windows the same way (C-1)."""

    def test_a_slug_and_its_day_count_mean_the_same(self) -> None:
        assert analytics_routes._days("90d") == 90
        assert analytics_routes._days("90") == 90
        assert analytics_routes._days("1y") == 365

    def test_an_unrecognised_value_resolves_to_the_default(self) -> None:
        for bad in ("banana", "", None, "0", "-5"):
            assert analytics_routes._days(bad) == DEFAULT_PERIOD.days, bad

    def test_all_time_is_the_shared_named_period(self) -> None:
        assert analytics_routes._days("all") == resolve_period("all").days

    def test_the_api_schema_publishes_the_five_values(self) -> None:
        """A client can discover the vocabulary from the OpenAPI document itself."""
        app = FastAPI()
        app.include_router(analytics_routes.router)
        spec = app.openapi()
        params = [
            param
            for path in spec["paths"].values()
            for operation in path.values()
            for param in operation.get("parameters", [])
            if param["name"] == "period"
        ]
        assert params, "no endpoint publishes a period parameter"
        for period_param in params:
            assert "7d/30d/90d/1y/all" in period_param["description"]
