"""Playwright E2E tests for the Dashboard page.

Verifies the dashboard renders correctly in both normal and degraded
(DB offline) modes — stats bar, top artists / top tracks cards, daily
trend chart, genre distribution section, and navigation sidebar.
"""

import re

import pytest
from playwright.sync_api import Page, expect

BASE_URL = "http://localhost:8765"


@pytest.mark.e2e
class TestDashboardPage:
    """Dashboard page rendering and layout."""

    def test_page_title_and_header(self, page: Page, server: None) -> None:
        """The page title and H1 heading should indicate the Dashboard."""
        page.goto(f"{BASE_URL}/", wait_until="domcontentloaded")
        expect(page).to_have_title("Dashboard — Spotify AI Analytics")
        heading = page.locator("h1.page-title")
        expect(heading).to_be_visible()
        assert "Dashboard" in heading.text_content()

    def test_sidebar_nav_links(self, page: Page, server: None) -> None:
        """All main navigation links should be present in the sidebar."""
        page.goto(f"{BASE_URL}/", wait_until="domcontentloaded")
        sidebar = page.locator("aside.sidebar")
        expect(sidebar).to_be_visible()

        links = sidebar.locator("a.sidebar-link")
        link_texts = links.all_text_contents()
        expected = ["Dashboard", "Chat", "Insights", "Recommend", "Memory"]
        for label in expected:
            assert any(label in t for t in link_texts), f"Missing sidebar link: {label}"

    def test_dashboard_active_sidebar(self, page: Page, server: None) -> None:
        """The Dashboard sidebar link should have the active class."""
        page.goto(f"{BASE_URL}/", wait_until="domcontentloaded")
        dash_link = page.locator('a.sidebar-link[href="/"]')
        expect(dash_link).to_have_class(re.compile(r"active"))

    def test_render_in_normal_mode(self, page: Page, server: None) -> None:
        """When DB is available, dashboard sections should render.

        This test passes whether the page shows normal content or the
        degraded banner — both are valid render states depending on the
        environment.
        """
        page.goto(f"{BASE_URL}/", wait_until="domcontentloaded")

        # Either the stats bar section is visible (normal mode)
        # or the degraded banner is visible (DB offline).
        stats_bar = page.locator("#stats-bar-section")
        degraded = page.locator(".degraded-banner")

        if degraded.is_visible():
            # Degraded mode: verify the banner text
            expect(degraded.locator("strong")).to_have_text("Database unavailable")
        else:
            # Normal mode: verify the stats bar rendered
            expect(stats_bar).to_be_visible()

    def test_top_artists_card(self, page: Page, server: None) -> None:
        """The top-artists card should have a heading."""
        page.goto(f"{BASE_URL}/", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — top artists card not rendered")

        card = page.locator("#top-artists-card")
        expect(card).to_be_visible()
        card_title = card.locator(".card-title")
        expect(card_title).to_be_visible()
        assert "Top Artists" in card_title.text_content()

    def test_top_tracks_card(self, page: Page, server: None) -> None:
        """The top-tracks card should have a heading."""
        page.goto(f"{BASE_URL}/", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — top tracks card not rendered")

        card = page.locator("#top-tracks-card")
        expect(card).to_be_visible()
        card_title = card.locator(".card-title")
        expect(card_title).to_be_visible()
        assert "Top Tracks" in card_title.text_content()

    def test_daily_trend_card(self, page: Page, server: None) -> None:
        """The daily trend card should have a heading."""
        page.goto(f"{BASE_URL}/", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — daily trend card not rendered")

        card = page.locator("#daily-trend-card")
        expect(card).to_be_visible()
        card_title = card.locator(".card-title")
        expect(card_title).to_be_visible()
        assert "Daily Listening Trend" in card_title.text_content()

    def test_period_selector_buttons(self, page: Page, server: None) -> None:
        """Period selector buttons should be present on top artists card."""
        page.goto(f"{BASE_URL}/", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — period selectors not rendered")

        card = page.locator("#top-artists-card")
        buttons = card.locator(".period-btn")
        expect(buttons.first).to_be_visible()
        button_texts = buttons.all_text_contents()
        for label in ("7d", "30d", "90d", "1y", "All"):
            assert any(label in t.strip() for t in button_texts), (
                f"Missing period button: {label}"
            )

    def test_genres_card(self, page: Page, server: None) -> None:
        """The genres card should have a heading."""
        page.goto(f"{BASE_URL}/", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — genres card not rendered")

        card = page.locator("#genres-card")
        expect(card).to_be_visible()
        card_title = card.locator(".card-title")
        expect(card_title).to_be_visible()
        assert "Genre Distribution" in card_title.text_content()
