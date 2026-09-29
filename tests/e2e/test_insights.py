"""Playwright E2E tests for the Insights page.

Verifies the deep analysis page renders correctly in both normal and
degraded modes — monthly trend chart, day-of-week breakdown, skip rate,
platform breakdown, and listening profile metrics.
"""

import re

import pytest
from playwright.sync_api import Page, expect

BASE_URL = "http://localhost:8765"


@pytest.mark.e2e
class TestInsightsPage:
    """Insights page rendering and layout."""

    def test_page_title_and_header(self, page: Page, server: None) -> None:
        """The page title and H1 heading should indicate Insights."""
        page.goto(f"{BASE_URL}/insights", wait_until="domcontentloaded")
        expect(page).to_have_title("Insights — Spotify AI Analytics")
        heading = page.locator("h1.page-title")
        expect(heading).to_be_visible()
        assert "Insights" in heading.text_content()

    def test_insights_active_sidebar(self, page: Page, server: None) -> None:
        """The Insights sidebar link should have the active class."""
        page.goto(f"{BASE_URL}/insights", wait_until="domcontentloaded")
        link = page.locator('a.sidebar-link[href="/insights"]')
        expect(link).to_have_class(re.compile(r"active"))

    def test_render_in_degraded_or_normal_mode(self, page: Page, server: None) -> None:
        """Page renders in normal or degraded mode — both are valid."""
        page.goto(f"{BASE_URL}/insights", wait_until="domcontentloaded")

        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            expect(degraded.locator("strong")).to_have_text("Database unavailable")
        else:
            # Normal mode: stats bar should be present
            stats_bar = page.locator(".dashboard-section").first
            expect(stats_bar).to_be_visible()

    def test_monthly_trend_card(self, page: Page, server: None) -> None:
        """The monthly trend card should have a heading."""
        page.goto(f"{BASE_URL}/insights", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — monthly trend card not rendered")

        card = page.locator("#monthly-trend-card")
        expect(card).to_be_visible()
        card_title = card.locator(".card-title")
        expect(card_title).to_be_visible()
        assert "Monthly Listening Trend" in card_title.text_content()

    def test_monthly_trend_shows_chart_or_empty(self, page: Page, server: None) -> None:
        """The monthly trend card body shows either chart or empty state."""
        page.goto(f"{BASE_URL}/insights", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — trend content not rendered")

        card_body = page.locator("#monthly-trend-card .card-body")

        # Either an SVG chart or an empty-state paragraph
        svg = card_body.locator("svg.trend-chart-svg")
        empty_state = card_body.locator(".empty-state")

        assert svg.is_visible() or empty_state.is_visible(), (
            "Expected either a chart SVG or empty-state in monthly trend card"
        )

    def test_day_of_week_card(self, page: Page, server: None) -> None:
        """The day-of-week card should have a heading."""
        page.goto(f"{BASE_URL}/insights", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — day-of-week card not rendered")

        card = page.locator("#dow-card")
        expect(card).to_be_visible()
        assert "Listening by Day of Week" in card.locator(".card-title").text_content()

    def test_skip_rate_card(self, page: Page, server: None) -> None:
        """The skip-rate card should have a heading."""
        page.goto(f"{BASE_URL}/insights", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — skip-rate card not rendered")

        card = page.locator("#skip-rate-card")
        expect(card).to_be_visible()
        assert "Skip Rate" in card.locator(".card-title").text_content()

    def test_insight_metrics_visible(self, page: Page, server: None) -> None:
        """Metric tiles should be present when DB is available."""
        page.goto(f"{BASE_URL}/insights", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — metrics not rendered")

        grids = page.locator(".insight-metrics-grid")
        assert grids.count() >= 1, "no insight metric grid rendered"
        for index in range(grids.count()):
            grid = grids.nth(index)
            expect(grid).to_be_visible()
            count = grid.locator(".insight-metric").count()
            assert count >= 2, f"grid {index}: expected >= 2 metrics, got {count}"

        # The all-time tile is the one figure this page can always produce from
        # the database, so pin *that* to a real number: a grid of "—"
        # placeholders passed the old count-only assertion.
        total = page.locator(
            ".insight-metric",
            has=page.locator(".insight-metric-label", has_text="Total Plays All-Time"),
        )
        expect(total).to_have_count(1)
        value = total.locator(".insight-metric-value").inner_text().strip()
        assert value != "—", "Total Plays All-Time rendered its empty placeholder"
        assert int(value.replace(",", "")) > 0, (
            f"implausible all-time play count: {value}"
        )

    def test_subtitle_visible(self, page: Page, server: None) -> None:
        """The page subtitle should be present.

        Two elements carry ``p.page-subtitle`` here (the page header and the
        vibe-search section), so the old single-locator form failed in
        Playwright strict mode against a correct page.  Check the whole set.
        """
        page.goto(f"{BASE_URL}/insights", wait_until="domcontentloaded")
        subtitles = page.locator("p.page-subtitle")
        expect(subtitles.first).to_be_visible()
        texts = [t.strip() for t in subtitles.all_text_contents()]
        assert texts, "no page subtitle rendered"
        assert all(texts), f"an element with class page-subtitle is empty: {texts}"
        assert "Deep analysis" in texts[0]
