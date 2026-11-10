"""B-7 · the theme toggle in a real engine.

The plain suite can read the markup and the token sheet, but three claims only
a browser can answer, so they are answered here:

* the choice the server rendered is the colour the page actually paints
  (computed styles, not the attribute we asked for);
* ``prefers-color-scheme`` on a browser that has never chosen a theme really
  selects the light palette — that is a CSS media query, and a string search
  cannot prove it applies;
* the toggle is a working control: it changes the theme, the script stores the
  choice, and a later page load comes back in the chosen theme with scripting
  switched off (which is also the strongest available evidence that no script
  runs between the response and the paint).

What is *not* measured here is the paint itself: there is no frame-by-frame
assertion that no white flash occurs.  The claim that it cannot, rests on the
theme being in the server's own HTML (asserted below) rather than applied after
load, and that is stated as a structural argument, not as a measurement.
"""

from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Iterator

import pytest
from playwright.sync_api import Browser, BrowserContext
from sqlalchemy import text

from spotify_ai.db.session import sync_engine

BASE_URL = "http://localhost:8765"
#: A page the shell renders at its own URL: ``/`` is the first-run dashboard,
#: which redirects a fresh profile to /onboarding, and these tests are about
#: the shell, not about that redirect.
PAGE_PATH = "/system-status"
#: The sidebar copy of the control (the section bar carries a second one).
TOGGLE = '.sidebar-theme [data-testid="theme-toggle"]'
COOKIE = "spotify_theme"

#: The light palette's surface and body text, from design-tokens.css.
LIGHT_SURFACE = "rgb(250, 250, 250)"
LIGHT_TEXT = "rgb(26, 26, 26)"
DARK_SURFACE = "rgb(18, 18, 18)"
#: The sidebar's background comes from the legacy --bg-sidebar / --bg-primary.
LIGHT_SIDEBAR = "rgb(240, 240, 240)"
DARK_SIDEBAR = "rgb(13, 13, 20)"

HTML_THEME = re.compile(r'<html lang="en" data-theme="([^"]*)"')


def _context(browser: Browser, **kwargs) -> BrowserContext:
    return browser.new_context(ignore_https_errors=True, **kwargs)


def _stored(context: BrowserContext, theme: str) -> None:
    context.add_cookies([{"name": COOKIE, "value": theme, "url": BASE_URL}])


def _theme(page) -> str:
    return page.evaluate("document.documentElement.getAttribute('data-theme')")


def _colour(page, selector: str, prop: str) -> str:
    return page.evaluate(
        "([selector, prop]) => getComputedStyle(document.querySelector(selector))[prop]",
        [selector, prop],
    )


def _channels(colour: str) -> tuple[float, float, float]:
    """The RGB channels of any computed colour, 0–255.

    The shell's surfaces are glass — ``color(srgb 1 1 1 / 0.88)`` — so an exact
    string match against the opaque token would fail on a tint that is
    nonetheless the light surface.  Compositing is the palette's business; this
    only asks which side of the scale the paint sits on.
    """
    numbers = [float(n) for n in re.findall(r"[\d.]+", colour)]
    if colour.startswith("color(srgb"):
        return (numbers[0] * 255, numbers[1] * 255, numbers[2] * 255)
    return (numbers[0], numbers[1], numbers[2])


# ---------------------------------------------------------------------------
# Isolation: the choice lives on the profile now, and this module clicks it
# ---------------------------------------------------------------------------
#: The ``sync_state.source`` B-7 writes the owner's theme under.
THEME_SOURCE = "web_theme"


def _stored_theme_row() -> dict | None:
    """The row's ``details``, or ``None`` when there is no row (or no database).

    The synchronous engine on purpose: this suite is sync (Playwright's own
    API in the main thread), and an async engine shared across several
    ``asyncio.run`` calls is bound to the first loop and refuses the next.
    """
    with contextlib.suppress(Exception):
        with sync_engine.connect() as connection:
            return connection.execute(
                text("select details from sync_state where source = :source"),
                {"source": THEME_SOURCE},
            ).scalar_one_or_none()
    return None


def _replace_theme_row(details: dict | None) -> None:
    """Set the owner's stored choice to *details*, or remove the row for ``None``."""
    with sync_engine.begin() as connection:
        connection.execute(
            text("delete from sync_state where source = :source"),
            {"source": THEME_SOURCE},
        )
        if details is not None:
            connection.execute(
                text(
                    "insert into sync_state (source, details)"
                    " values (:source, cast(:details as jsonb))"
                ),
                {"source": THEME_SOURCE, "details": json.dumps(details)},
            )


@pytest.fixture(autouse=True)
def _the_profile_has_no_stored_theme(server: None) -> Iterator[None]:
    """Clear the stored choice around every test in this module, then put it back.

    B-7 moved the choice onto the profile, which is server state shared by
    every browser — and ``TestTheControl`` clicks the toggle, which *writes*
    it.  Two consequences this fixture pays for, because the assertions below
    are about the shell and about a profile that has never chosen:

    * before each test the row is cleared, so "nothing is stored" (the
      ``auto`` baselines and the ``prefers-color-scheme`` tests) is true
      however the previous run left the database;
    * after each test the row that was there before is put back, so this
      module does not quietly change the owner's profile — or the baseline
      of a later module.

    A database that cannot be reached is not an error here: the app renders
    ``auto`` without reading anything, which is what these tests want anyway.
    """
    prior = _stored_theme_row()
    with contextlib.suppress(Exception):
        _replace_theme_row(None)
    yield
    with contextlib.suppress(Exception):
        _replace_theme_row(prior)


# ---------------------------------------------------------------------------
# The server's own HTML, not a script's afterthought
# ---------------------------------------------------------------------------


class TestTheThemeIsServerRendered:
    def test_the_stored_choice_is_in_the_response_before_any_script(
        self, browser: Browser, server: None
    ) -> None:
        """The raw response carries the theme; nothing has to run to apply it.

        This is what makes "no flash" structural: the attribute is in the
        bytes the browser parses, so the first paint is already correct.
        """
        context = _context(browser)
        try:
            _stored(context, "light")
            raw = context.request.get(f"{BASE_URL}{PAGE_PATH}").text()
            assert 'data-theme="light"' in raw

            context.clear_cookies()
            raw = context.request.get(f"{BASE_URL}{PAGE_PATH}").text()
            assert HTML_THEME.search(raw).group(1) == "auto"
        finally:
            context.close()

    def test_javascript_off_still_renders_the_stored_choice(
        self, browser: Browser, server: None
    ) -> None:
        context = _context(browser, java_script_enabled=False)
        try:
            _stored(context, "light")
            page = context.new_page()
            page.goto(f"{BASE_URL}{PAGE_PATH}", wait_until="load")
            # No evaluate() here on purpose: with scripting disabled the point
            # is that the DOM itself already says light.
            html = page.content()
            assert 'data-theme="light"' in html
            assert 'data-testid="theme-toggle"' in html
        finally:
            context.close()


# ---------------------------------------------------------------------------
# What the palette actually paints
# ---------------------------------------------------------------------------


class TestTheRenderedColours:
    def test_the_stored_light_theme_paints_light(
        self, browser: Browser, server: None
    ) -> None:
        context = _context(browser)
        try:
            _stored(context, "light")
            page = context.new_page()
            page.goto(f"{BASE_URL}{PAGE_PATH}", wait_until="domcontentloaded")
            assert _theme(page) == "light"
            assert _colour(page, "body", "backgroundColor") == LIGHT_SURFACE
            assert _colour(page, "body", "color") == LIGHT_TEXT
            # The sidebar is painted from the *legacy* names in style.css;
            # this is the assertion that the light override really reaches
            # the shell and not only the component layer.
            light = _channels(_colour(page, ".sidebar", "backgroundColor"))
            assert min(light) > 200, f"the light shell tinted dark: {light}"
            assert (
                page.evaluate("getComputedStyle(document.documentElement).colorScheme")
                == "light"
            )
        finally:
            context.close()

    def test_the_stored_dark_theme_paints_dark(
        self, browser: Browser, server: None
    ) -> None:
        context = _context(browser)
        try:
            _stored(context, "dark")
            page = context.new_page()
            page.goto(f"{BASE_URL}{PAGE_PATH}", wait_until="domcontentloaded")
            assert _theme(page) == "dark"
            assert _colour(page, "body", "backgroundColor") == DARK_SURFACE
            dark = _channels(_colour(page, ".sidebar", "backgroundColor"))
            assert max(dark) < 60, f"the dark shell tinted light: {dark}"
        finally:
            context.close()


# ---------------------------------------------------------------------------
# The browser that has never chosen
# ---------------------------------------------------------------------------


class TestPrefersColorScheme:
    @pytest.mark.parametrize(
        ("preference", "scheme", "surface"),
        [("light", "light", LIGHT_SURFACE), ("dark", "dark", DARK_SURFACE)],
    )
    def test_the_operating_system_decides_when_nothing_is_stored(
        self, browser: Browser, server: None, preference: str, scheme: str, surface: str
    ) -> None:
        context = _context(browser, color_scheme=preference)
        try:
            page = context.new_page()
            page.goto(f"{BASE_URL}{PAGE_PATH}", wait_until="domcontentloaded")
            # The marker still says "auto": the template must not guess.
            assert _theme(page) == "auto"
            assert _colour(page, "body", "backgroundColor") == surface, (
                f"prefers-color-scheme: {preference} did not select the {scheme} palette"
            )
            assert (
                page.evaluate("getComputedStyle(document.documentElement).colorScheme")
                == scheme
            )
        finally:
            context.close()

    def test_a_chosen_theme_beats_the_operating_system(
        self, browser: Browser, server: None
    ) -> None:
        context = _context(browser, color_scheme="dark")
        try:
            _stored(context, "light")
            page = context.new_page()
            page.goto(f"{BASE_URL}{PAGE_PATH}", wait_until="domcontentloaded")
            assert _theme(page) == "light"
            assert _colour(page, "body", "backgroundColor") == LIGHT_SURFACE
        finally:
            context.close()


# ---------------------------------------------------------------------------
# The control
# ---------------------------------------------------------------------------


class TestTheControl:
    def test_it_switches_the_theme_and_the_choice_survives_a_reload(
        self, browser: Browser, server: None
    ) -> None:
        context = _context(browser, color_scheme="dark")
        try:
            page = context.new_page()
            page.goto(f"{BASE_URL}{PAGE_PATH}", wait_until="domcontentloaded")
            assert _theme(page) == "auto"

            with page.expect_navigation(wait_until="domcontentloaded"):
                page.click(TOGGLE)

            assert "theme=light" in page.url, page.url
            assert _theme(page) == "light"
            assert _colour(page, "body", "backgroundColor") == LIGHT_SURFACE

            # The memory theme.js writes, read back through the browser's own
            # cookie jar rather than trusted from the script's source.
            cookies = {cookie["name"]: cookie["value"] for cookie in context.cookies()}
            assert cookies.get(COOKIE) == "light", cookies

            # A later page, with an address that names no theme at all.
            page.goto(f"{BASE_URL}/insights", wait_until="domcontentloaded")
            assert _theme(page) == "light"
            assert _colour(page, "body", "backgroundColor") == LIGHT_SURFACE
        finally:
            context.close()

    def test_the_toggle_offers_the_other_theme(
        self, browser: Browser, server: None
    ) -> None:
        context = _context(browser)
        try:
            _stored(context, "light")
            page = context.new_page()
            page.goto(f"{BASE_URL}{PAGE_PATH}", wait_until="domcontentloaded")
            assert "Switch to the dark theme" in page.inner_text(TOGGLE)
        finally:
            context.close()

    def test_the_control_is_a_real_tap_target(
        self, browser: Browser, server: None
    ) -> None:
        """B-5's 44 px floor applies to this control too."""
        context = _context(browser)
        try:
            page = context.new_page()
            page.goto(f"{BASE_URL}{PAGE_PATH}", wait_until="domcontentloaded")
            box = page.locator(TOGGLE).bounding_box()
            assert box is not None
            assert box["width"] >= 44 and box["height"] >= 44, box
        finally:
            context.close()


# ---------------------------------------------------------------------------
# Why the profile store has no test here
# ---------------------------------------------------------------------------
# The choice on the profile is asserted in tests/test_theme_toggle.py, whose
# app carries a stub ``sync_state``: there the store can be written and read
# from a client that shares no cookie jar, which is the whole claim.  It is not
# asserted here because this module drives the *real* server against the
# *owner's real* database, and there is no way back: the row is one per owner
# (``source`` is the primary key), the control has no "clear" state to write,
# so a test that sets it would leave the owner's profile changed - and would
# make the "nothing is stored" baseline in the tests above false for every
# later run.  A browser-level version of this claim needs a disposable
# database, not a disposable cookie.
