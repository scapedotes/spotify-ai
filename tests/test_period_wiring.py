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
TEMPLATES = Path(pages.__file__).resolve().parent / "templates"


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

    async def listening_clock(self) -> Any:
        """The clock is period-less by design (C-7): it is the whole-history histogram."""
        return self._record("listening_clock", None)

    async def tempo_breakdown(self, *, period_days: int) -> Any:
        return self._record("tempo_breakdown", period_days)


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
        assert (
            '_chart_data(request, service, chart_type, period_ctx["period"])' in SOURCE
        )
        assert re.search(r"chart_type: str, period: int", SOURCE)

    def test_the_all_time_window_is_a_named_period_not_a_number(self) -> None:
        assert 'resolve_period("all")' in SOURCE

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


class TestTheOneControl:
    """C-1's headline: ONE control, five values, and the choice reflected in the URL.

    Before this, the dashboard carried four separate selectors (three widgets x 7/30/90 hardcoded,
    plus a lazy load pinned to 30) and a ``{% with period = 30 %}`` shadow inside each card, so the
    active chip was always "30d" no matter what the page had resolved.
    """

    def page(self, path: str) -> str:
        client, _ = client_and_recorder()
        response = client.get(path)
        assert response.status_code == 200, path
        return response.text

    def test_the_dashboard_offers_exactly_the_five_values(self) -> None:
        html = self.page("/dashboard?period=1y")
        assert html.count('data-period="') == 5
        for slug in ("7d", "30d", "90d", "1y", "all"):
            assert f'data-period="{slug}"' in html, slug

    def test_exactly_one_value_is_current(self) -> None:
        html = self.page("/dashboard?period=1y")
        assert html.count('data-period="1y"') == 1
        assert (
            len(re.findall(r'data-period="[^"]+"[^>]*aria-selected="true"', html)) == 1
        )
        assert re.search(r'data-period="1y"[^>]*aria-selected="true"', html)

    def test_the_control_is_a_link_so_the_choice_is_in_the_url(self) -> None:
        html = self.page("/dashboard?period=90d")
        for slug in ("7d", "30d", "90d", "1y", "all"):
            assert f'href="?period={slug}"' in html, slug

    def test_every_lazy_widget_asks_for_the_requested_period(self) -> None:
        """The old markup pinned each fragment to its own 7/30/90 button or a bare 30."""
        html = self.page("/dashboard?period=1y")
        asked = set(re.findall(r'hx-get="[^"]*period=([^&"]+)', html))
        assert asked == {"1y"}, asked

    def test_no_screen_carries_a_second_control(self) -> None:
        for name in ("dashboard.html", "explore.html"):
            source = (TEMPLATES / name).read_text()
            assert source.count("period-selector") == 0, (
                name
            )  # it lives in the partial now
            assert "_period_selector.html" in source, name

    def test_the_explorer_shares_the_same_control_and_keeps_its_chart(self) -> None:
        html = self.page("/explore?period=7d")
        assert html.count('data-period="') == 5
        assert re.search(r'data-period="7d"[^>]*aria-selected="true"', html)
        assert "chart_type=bar&amp;period=30d" in html

    def test_a_bad_period_is_visible_on_the_page_not_just_in_the_context(self) -> None:
        html = self.page("/dashboard?period=banana")
        assert 'data-testid="period-fallback"' in html
        assert "banana" in html
        assert re.search(r'data-period="30d"[^>]*aria-selected="true"', html)

    def test_a_good_period_has_no_note(self) -> None:
        assert 'data-testid="period-fallback"' not in self.page("/dashboard?period=90d")

    def test_the_control_comes_from_the_resolver_table(self) -> None:
        """A sixth value could not appear in the HTML without appearing in the table."""
        context = pages._period_context("30d")
        assert [p["slug"] for p in context["periods"]] == [
            "7d",
            "30d",
            "90d",
            "1y",
            "all",
        ]
        assert all(p["label"] for p in context["periods"])


class TestACustomRangeIsNotAFifthValue:
    """The explorer's date-range picker asks for an arbitrary window.

    That is not one of C-1's five values and cannot be written as a slug, so it travels as
    `period_days`. Without this the picker would silently show the default: it always sent a day
    count, and the five-value table does not know what to do with 45 - it falls back.
    """

    def test_a_picked_range_reaches_the_chart(self) -> None:
        client, recorder = client_and_recorder()
        response = client.get("/explore/chart?chart_type=bar&period_days=45")
        assert response.status_code == 200
        assert window_for(recorder.calls, "top_tracks") == 45

    def test_the_range_wins_over_the_selector(self) -> None:
        client, recorder = client_and_recorder()
        client.get("/explore/chart?chart_type=bar&period=1y&period_days=45")
        assert window_for(recorder.calls, "top_tracks") == 45

    def test_the_selector_still_works_without_a_range(self) -> None:
        client, recorder = client_and_recorder()
        client.get("/explore/chart?chart_type=bar&period=90d")
        assert window_for(recorder.calls, "top_tracks") == 90

    def test_a_range_outside_the_documented_bound_is_refused(self) -> None:
        """An explicit numeric range has a bound; an unknown *slug* falls back instead. Both are
        deliberate: a stale link must render, and a nonsensical range must not."""
        client, _ = client_and_recorder()
        assert (
            client.get("/explore/chart?chart_type=bar&period_days=99999").status_code
            == 422
        )

    def test_the_page_tells_its_script_which_window_is_in_force(self) -> None:
        """`PERIOD_SLUG` is how the script keeps the CSV link and the reset in step with the URL."""
        client, _ = client_and_recorder()
        html = client.get("/explore?period=1y").text
        assert 'var PERIOD_SLUG = "1y"' in html
