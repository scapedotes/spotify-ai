"""Playwright E2E tests for the Recommendations page.

Verifies the recommendations page renders correctly — seed track search
card, queue section (hidden initially), feedback toast, and navigation
sidebar integration.
"""

import re

import pytest
from playwright.sync_api import Page, expect

BASE_URL = "http://localhost:8765"


@pytest.mark.e2e
class TestRecommendationsPage:
    """Recommendations page rendering and layout."""

    def test_page_title_and_header(self, page: Page, server: None) -> None:
        """The page title and H1 heading should indicate Recommendations."""
        page.goto(f"{BASE_URL}/recommend", wait_until="domcontentloaded")
        expect(page).to_have_title("Recommendations — Spotify AI Analytics")
        heading = page.locator("h1.page-title")
        expect(heading).to_be_visible()
        assert "Recommendations" in heading.text_content()

    def test_recommend_active_sidebar(self, page: Page, server: None) -> None:
        """The Recommend sidebar link should have the active class."""
        page.goto(f"{BASE_URL}/recommend", wait_until="domcontentloaded")
        link = page.locator('a.sidebar-link[href="/recommend"]')
        expect(link).to_have_class(re.compile(r"active"))

    def test_seed_track_section_visible(self, page: Page, server: None) -> None:
        """The seed track card with search input should be visible."""
        page.goto(f"{BASE_URL}/recommend", wait_until="domcontentloaded")
        # Not ``.card`` first: the first card is the recommendation list, which
        # is filled asynchronously, so this read the list's loading placeholder
        # and failed for a reason unrelated to the seed selector.
        seed_card = page.locator(".card").filter(has_text="Seed Track").first
        expect(seed_card).to_be_visible()
        card_title = seed_card.locator(".card-title")
        expect(card_title).to_be_visible()
        assert "Seed Track" in card_title.text_content()
        search = seed_card.locator("input#seed-search")
        expect(search).to_be_visible()
        expect(search).to_have_attribute("placeholder", "Search your top tracks...")

    def test_page_subtitle(self, page: Page, server: None) -> None:
        """The page subtitle should describe the page."""
        page.goto(f"{BASE_URL}/recommend", wait_until="domcontentloaded")
        subtitle = page.locator("p.page-subtitle").first
        expect(subtitle).to_be_visible()
        assert "Discover" in subtitle.text_content()

    def test_feedback_toast_hidden(self, page: Page, server: None) -> None:
        """The feedback toast should be present but not visible initially."""
        page.goto(f"{BASE_URL}/recommend", wait_until="domcontentloaded")
        toast = page.locator("#toast")
        expect(toast).to_be_hidden()

    def test_seed_search_input(self, page: Page, server: None) -> None:
        """The seed track search input should have a placeholder."""
        page.goto(f"{BASE_URL}/recommend", wait_until="domcontentloaded")
        search_input = page.locator("#seed-search")
        expect(search_input).to_be_visible()
        placeholder = search_input.get_attribute("placeholder")
        assert placeholder and "Search" in placeholder, (
            f"Unexpected search placeholder: {placeholder!r}"
        )

    def test_queue_hidden_initially(self, page: Page, server: None) -> None:
        """The queue section should be hidden when no recommendations loaded."""
        page.goto(f"{BASE_URL}/recommend", wait_until="domcontentloaded")
        queue_section = page.locator("#queue-section")
        expect(queue_section).to_be_hidden()

    def test_seed_preview_hidden_initially(self, page: Page, server: None) -> None:
        """The seed track preview should be hidden before a track is selected."""
        page.goto(f"{BASE_URL}/recommend", wait_until="domcontentloaded")
        seed_preview = page.locator("#seed-preview")
        expect(seed_preview).to_be_hidden()
