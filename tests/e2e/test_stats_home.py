"""C-2 · the stats home in a real browser.

Two of C-2's acceptance criteria are only observable in a browser:

* the three panels **collapse and the choice persists** across a reload, and
* the block adds **no horizontal overflow at 380 px** (the narrowest profile the
  project promised cannot scroll sideways).

The numbers themselves are asserted in ``tests/test_stats_home.py`` against the
query layer; here the page is driven the way an owner drives it, and the rows the
period-aware fragments return are read back out of the DOM.
"""

import pytest
from playwright.sync_api import Page, expect

BASE_URL = "http://localhost:8765"

PANELS = ("artists", "tracks", "genres")


def _goto(page: Page, url: str) -> None:
    page.goto(url, wait_until="domcontentloaded")


@pytest.mark.e2e
class TestStatsHomeCollapse:
    """Top artists / Top songs / Top genres, collapsible, one state remembered."""

    def test_the_three_panels_render(self, page: Page, server: None) -> None:
        _goto(page, f"{BASE_URL}/insights")
        panels = page.locator("#stats-home details[data-stats-panel]")
        expect(panels).to_have_count(3)
        for name in PANELS:
            panel = page.locator(f'#stats-home details[data-stats-panel="{name}"]')
            expect(panel).to_be_visible()
            expect(panel.locator("summary")).to_be_visible()

    def test_a_collapsed_panel_stays_collapsed_after_a_reload(
        self, page: Page, server: None
    ) -> None:
        _goto(page, f"{BASE_URL}/insights")
        panel = page.locator('#stats-home details[data-stats-panel="tracks"]')
        expect(panel).to_have_count(1)
        assert panel.get_attribute("open") is not None, "panels start open"

        panel.locator("summary").click()
        assert panel.get_attribute("open") is None, (
            "clicking the summary did not collapse it"
        )

        _goto(page, f"{BASE_URL}/insights")
        reopened = page.locator('#stats-home details[data-stats-panel="tracks"]')
        assert reopened.get_attribute("open") is None, (
            "the panel the owner collapsed came back open after a reload"
        )
        # A panel the owner left alone is untouched.
        untouched = page.locator('#stats-home details[data-stats-panel="artists"]')
        assert untouched.get_attribute("open") is not None


@pytest.mark.e2e
class TestStatsHomeNumbers:
    """The panels render the rows the period-aware fragments return."""

    def test_top_songs_lists_real_rows_with_play_counts(
        self, page: Page, server: None
    ) -> None:
        _goto(page, f"{BASE_URL}/insights?period=90d")
        ranked = page.locator('#stats-home [data-ranked-list="tracks"]')
        expect(ranked).to_be_visible(timeout=20000)

        bars = ranked.locator(".ranked-bar")
        rows = ranked.locator(".ranked-item")
        assert rows.count() > 0, "the top-songs panel rendered no rows"
        assert bars.count() == rows.count(), "a row is missing its proportional bar"

        plays = ranked.locator(".ranked-plays").first.inner_text()
        assert "plays" in plays and plays.strip() != "0 plays"

    def test_the_block_states_the_window_it_was_counted_over(
        self, page: Page, server: None
    ) -> None:
        _goto(page, f"{BASE_URL}/insights?period=90d")
        expect(page.locator('#stats-home [data-ranked-list="artists"]')).to_be_visible(
            timeout=20000
        )
        days = page.locator("#stats-home").get_attribute("data-period-days")
        assert days == "90", f"the 90d page states its window as {days!r}"
        label = page.locator('[data-testid="stats-home-window"]').inner_text().strip()
        assert label == "90 days", f"the heading states its window as {label!r}"


@pytest.mark.e2e
class TestStatsHomeNarrowViewport:
    """380 px: the stats home must not make the page scroll sideways."""

    def test_no_horizontal_overflow_at_380(self, page: Page, server: None) -> None:
        page.set_viewport_size({"width": 380, "height": 844})
        _goto(page, f"{BASE_URL}/insights")
        # Wait for the widest content (the loaded lists) before measuring.
        expect(page.locator('#stats-home [data-ranked-list="artists"]')).to_be_visible(
            timeout=20000
        )
        metrics = page.evaluate(
            """() => ({
                scrollWidth: document.scrollingElement.scrollWidth,
                clientWidth: document.scrollingElement.clientWidth,
            })"""
        )
        overflow = metrics["scrollWidth"] - metrics["clientWidth"]
        assert overflow <= 0, (
            f"the stats home makes /insights {overflow} px wider than the viewport "
            f"({metrics['scrollWidth']} px scrollWidth at 380 px)"
        )
