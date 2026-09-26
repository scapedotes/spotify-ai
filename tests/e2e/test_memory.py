"""Playwright E2E tests for the Memory Browser page.

Verifies the memory browser page renders correctly in both normal and
degraded modes — search bar, category filter tabs, memory list with
loading/empty states, and pagination controls.
"""

import re

import pytest
from playwright.sync_api import Page, expect

BASE_URL = "http://localhost:8765"


@pytest.mark.e2e
class TestMemoryPage:
    """Memory browser page rendering and layout."""

    def test_page_title_and_header(self, page: Page, server: None) -> None:
        """The page title and H1 heading should indicate Memory Browser."""
        page.goto(f"{BASE_URL}/memory", wait_until="domcontentloaded")
        expect(page).to_have_title("Memory Browser — Spotify AI Analytics")
        heading = page.locator("h1.page-title")
        expect(heading).to_be_visible()
        assert "Memory Browser" in heading.text_content()

    def test_memory_active_sidebar(self, page: Page, server: None) -> None:
        """The Memory sidebar link should have the active class."""
        page.goto(f"{BASE_URL}/memory", wait_until="domcontentloaded")
        link = page.locator('a.sidebar-link[href="/memory"]')
        expect(link).to_have_class(re.compile(r"active"))

    def test_render_in_degraded_or_normal_mode(self, page: Page, server: None) -> None:
        """Page renders in normal or degraded mode — both are valid."""
        page.goto(f"{BASE_URL}/memory", wait_until="domcontentloaded")

        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            expect(degraded.locator("strong")).to_have_text("Database unavailable")
        else:
            # Normal mode: search bar should be present
            search = page.locator("#memory-search")
            expect(search).to_be_visible()

    def test_search_input_present(self, page: Page, server: None) -> None:
        """A search input field should exist on the page."""
        page.goto(f"{BASE_URL}/memory", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — search input not rendered")
        search = page.locator("#memory-search")
        expect(search).to_be_visible()
        placeholder = search.get_attribute("placeholder")
        assert placeholder and "Search" in placeholder, (
            f"Unexpected search placeholder: {placeholder!r}"
        )

    def test_category_filter_tabs(self, page: Page, server: None) -> None:
        """Category filter tabs should be present when DB is available."""
        page.goto(f"{BASE_URL}/memory", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — category tabs not rendered")

        tabs = page.locator('[id^="tab-"]')
        expect(tabs.first).to_be_visible()
        tab_texts = tabs.all_text_contents()
        for label in ("All", "Preference", "Behavioral", "Observation"):
            assert any(label in t for t in tab_texts), f"Missing category tab: {label}"

    def test_memory_list_container(self, page: Page, server: None) -> None:
        """The memory list container should be present when DB is available."""
        page.goto(f"{BASE_URL}/memory", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — memory list not rendered")

        memory_list = page.locator("#memory-list")
        expect(memory_list).to_be_visible()

    def test_pagination_buttons(self, page: Page, server: None) -> None:
        """Pagination buttons should be present when DB is available."""
        page.goto(f"{BASE_URL}/memory", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — pagination not rendered")

        prev_btn = page.locator("#btn-prev")
        next_btn = page.locator("#btn-next")
        expect(prev_btn).to_be_visible()
        expect(next_btn).to_be_visible()

        page_label = page.locator("#page-label")
        expect(page_label).to_be_visible()
        assert "Page" in page_label.text_content()

    def test_clear_filter_button(self, page: Page, server: None) -> None:
        """A 'Clear filter' button should be present in the header."""
        page.goto(f"{BASE_URL}/memory", wait_until="domcontentloaded")
        clear_btn = page.locator("button", has_text="Clear filter")
        expect(clear_btn).to_be_visible()

    def test_memory_count_display(self, page: Page, server: None) -> None:
        """The memory count span should be present when DB is available."""
        page.goto(f"{BASE_URL}/memory", wait_until="domcontentloaded")
        degraded = page.locator(".degraded-banner")
        if degraded.is_visible():
            pytest.skip("DB unavailable — memory count not rendered")

        count_span = page.locator("#memory-count")
        expect(count_span).to_be_visible()
