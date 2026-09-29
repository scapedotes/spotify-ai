"""C-3 · the mood map, measured in a real browser.

The roadmap's acceptance has two browser-facing numbers and one structural one:

* **380 px has no horizontal overflow** - the mood map's grid (a scatter beside
  a ranked list, plus four counting tiles) must reflow rather than push the
  document sideways;
* the four named quadrant tiles exist and **tapping one filters the list below
  it**;
* the number of plotted dots equals the row count the server states on the
  block (``data-mapped-tracks``), so what is drawn is the query's own row count
  and not a sample.

The page is loaded with the app's own resolved periods, so this exercises the
real server-rendered path (``page_insights`` -> ``AnalyticsService.mood_map``).
"""

import pytest
from playwright.sync_api import Page, expect

BASE_URL = "http://localhost:8765"

#: The four roadmap names, in the order the map renders their tiles.
QUADRANTS = ("Happy", "Angry", "Sad", "Chill")

#: The width A-10's deploy smoke check and B-5's layout pass render at.
MOBILE_WIDTH = 380
MOBILE_HEIGHT = 844


@pytest.mark.e2e
class TestMoodMap:
    def _open(self, page: Page, query: str = "") -> None:
        page.goto(f"{BASE_URL}/insights{query}", wait_until="load")
        expect(page.locator("#mood-map")).to_be_visible()

    def test_the_four_named_quadrants_render(self, page: Page, server: None) -> None:
        self._open(page)
        for name in QUADRANTS:
            expect(page.locator(f'[data-mm-filter="{name}"]')).to_have_count(1)
        # The counts are stated, and are numbers (this is the period's real data).
        for name in QUADRANTS:
            value = page.locator(
                f'[data-testid="mood-count-{name.lower()}"]'
            ).inner_text()
            assert value.strip() != "", f"{name} rendered an empty count"
            assert int(value.replace(",", "")) >= 0

    def test_plotted_dots_equal_the_stated_row_count(
        self, page: Page, server: None
    ) -> None:
        self._open(page)
        dots = page.eval_on_selector(
            "#mood-map", "el => el.querySelectorAll('.mood-point').length"
        )
        stated = int(page.get_attribute("#mood-map", "data-mapped-tracks") or "0")
        assert stated > 0, "the mood map rendered no tracks"
        assert dots == stated, f"{dots} dots drawn for {stated} rows"

    def test_the_excluded_figure_is_stated(self, page: Page, server: None) -> None:
        """A track the map cannot place is named as excluded, not hidden."""
        self._open(page)
        summary = page.locator('[data-testid="mood-map-summary"]')
        expect(summary).to_contain_text("played tracks")
        excluded = int(page.get_attribute("#mood-map", "data-excluded-tracks") or "0")
        if excluded:
            expect(summary).to_contain_text("excluded")
        else:
            expect(summary).to_contain_text("usable audio features")

    def test_tapping_a_quadrant_filters_the_list(
        self, page: Page, server: None
    ) -> None:
        self._open(page)
        items = page.locator("#mood-map [data-mm-quadrant]")
        total = items.count()
        assert total > 0, "the mood map rendered no list rows"

        # Whatever quadrant the first tile names, that is the filter under test.
        name = page.get_attribute("#mood-map [data-mm-filter]", "data-mm-filter")
        assert name is not None, "the first quadrant tile has no name"
        page.click(f'[data-mm-filter="{name}"]')

        visible = page.eval_on_selector_all(
            "#mood-map [data-mm-quadrant]",
            "els => els.filter(e => !e.hidden).length",
        )
        matching = page.eval_on_selector_all(
            "#mood-map [data-mm-quadrant]",
            f"els => els.filter(e => e.getAttribute('data-mm-quadrant') === {name!r}).length",
        )
        assert visible == matching, f"{visible} shown, {matching} are {name}"
        expect(page.locator('[data-testid="mood-list-filter"]')).to_contain_text(name)

        # Tapping it again clears the filter.
        page.click(f'[data-mm-filter="{name}"]')
        visible_again = page.eval_on_selector_all(
            "#mood-map [data-mm-quadrant]",
            "els => els.filter(e => !e.hidden).length",
        )
        assert visible_again == total

    @pytest.mark.parametrize("query", ["", "?period=1y"], ids=["default", "1y"])
    def test_no_horizontal_overflow_at_380px(
        self, page: Page, server: None, query: str
    ) -> None:
        page.set_viewport_size({"width": MOBILE_WIDTH, "height": MOBILE_HEIGHT})
        self._open(page, query)

        # The block itself, then the whole document.
        block = page.eval_on_selector(
            "#mood-map", "el => el.scrollWidth - el.clientWidth"
        )
        assert block <= 0, f"the mood map overflows its column by {block} px"
        overflow = page.evaluate(
            "document.scrollingElement.scrollWidth - document.scrollingElement.clientWidth"
        )
        assert overflow <= 0, f"the document is {overflow} px wider than 380 px"

        # The four tiles and the plot are still there at the narrow width.
        for name in QUADRANTS:
            expect(page.locator(f'[data-mm-filter="{name}"]')).to_be_visible()
        expect(page.locator("#mood-map svg.mood-scatter")).to_be_visible()
