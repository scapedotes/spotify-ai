"""B-2 · bottom tab navigation with five destinations.

The bar is the app's navigation: **Home · Library · Discover · Chat · You**,
each one a plain ``<a href>`` with its own URL, the current destination marked
in the response itself (no script).  This module measures the three things the
roadmap asks for:

(a) the five destinations exist, in order, as links, and exactly one of them is
    marked for the page you are on — deep links and aliases included;
(b) every page the router serves has a home in the mapping, and every page is
    reachable from any tab in at most two taps (tab, then the section switcher);
(c) the bar's CSS states no colour or spacing literal of its own — the ratchet
    ceiling in ``tests/test_design_tokens.py`` must not move for this item.

The mapping is read out of the rendered HTML, not restated: if ``base.html``
loses a page, the constants here disagree with the response and these tests
fail.  The page list itself is derived from ``pages.router``, so a page added
to the router without a tab is a failure rather than a page nobody can reach.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import HTMLResponse

from spotify_ai.web import pages

WEB_DIR = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
BASE = WEB_DIR / "templates" / "base.html"
STYLE = WEB_DIR / "static" / "style.css"

#: The five destinations, in the order the bar must render them:
#: ``(tab id, label, landing href)``.
TABS: tuple[tuple[str, str, str], ...] = (
    ("home", "Home", "/dashboard"),
    # D-1 moved the Library tab's landing from /insights to the playlist grid:
    # the row calls that grid "the images' front door to playlists", and IMG-8
    # puts the library's search in the grid's own header.  Insights keeps its
    # place in the section switcher below, so it stays one tap away.
    ("library", "Library", "/library"),
    # E-1 moved the Discover landing from /recommend to the hub the images draw
    # (IMG-3/IMG-4): the five named surfaces are one tap from it, and
    # Recommendations keeps its place in the switcher, so it stays one tap away.
    ("discover", "Discover", "/discover"),
    # The chatbox is the app's default landing page at ``/``.
    ("chat", "Chat", "/"),
    ("you", "You", "/memory"),
)

#: Every page of the app, and the tab that owns it.  ``/`` and ``/dashboard``
#: are the same page (the router aliases them), which is why the alias is here
#: and not in the section switcher.  :func:`_router_pages` asserts this covers
#: the router exactly.
PAGE_SECTION: dict[str, str] = {
    "/": "chat",
    "/chat": "chat",
    "/dashboard": "home",
    "/onboarding": "home",
    "/library": "library",
    "/playlists": "library",
    "/insights": "library",
    # C-12's year in review is an insight surface, so it lives beside Insights
    # in the Library tab rather than behind a sixth destination.
    "/year-in-review": "library",
    "/explore": "library",
    "/visualizer": "library",
    "/history": "library",
    # C-11's dated view: the Library tab already owns the surfaces that read
    # the history back (Insights, History), and it is one tap from History.
    "/time-machine": "library",
    "/discover": "discover",
    "/recommend": "discover",
    "/cultural": "discover",
    "/quiz": "discover",
    "/memory": "you",
    "/compatibility": "you",
    "/system-status": "you",
    "/digest": "you",
    # G-6's job history: the "You" tab already owns the surfaces that report on
    # the system (Status, Digest), and job runs are the third one.
    "/jobs": "you",
    # S5 · Settings is a system surface: it lives beside Status and Jobs, and
    # the header's gear reaches it from anywhere in one tap.
    "/settings": "you",
}

#: Pages the router serves under two paths.  ``/chat`` is the same chat surface
#: as the default landing ``/``: it belongs to the Chat tab but is not a second
#: destination, so the section switcher names the canonical path only.
ALIASES: dict[str, str] = {"/chat": "/"}

#: The pages the section switcher offers inside each tab (the landing first).
SECTION_PAGES: dict[str, tuple[str, ...]] = {
    "home": ("/dashboard", "/onboarding"),
    "library": (
        "/library",
        "/playlists",
        "/insights",
        "/year-in-review",
        "/explore",
        "/visualizer",
        "/history",
        "/time-machine",
    ),
    "discover": ("/discover", "/recommend", "/cultural", "/quiz"),
    "chat": ("/",),
    "you": (
        "/memory",
        "/compatibility",
        "/system-status",
        "/digest",
        "/jobs",
        "/settings",
    ),
}

#: The breakpoint query style.css is allowed to name: design-tokens.css tells
#: consumers to copy these exact strings rather than invent widths.
CANONICAL_QUERY = "@media (max-width: 768px)"

COLOUR_LITERAL = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(")
SPACING_LITERAL = re.compile(r"(?<![\w-])\d+(?:\.\d+)?(?:px|rem|em)(?![\w-])")

#: Marker that starts the B-2 block at the end of style.css.
B2_CSS_MARKER = "Bottom tab navigation (B-2)"


# ---------------------------------------------------------------------------
# Reading the navigation back out of a response
# ---------------------------------------------------------------------------


class _NavParser(HTMLParser):
    """Collects the tab bar's links and the section switcher's links."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tabs: list[dict[str, str]] = []
        self.sections: dict[str, list[dict[str, str]]] = {}
        self.sidebar: list[str] = []
        self.section: str | None = None
        self._open: tuple[str, dict[str, str]] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key: (value or "") for key, value in attrs}
        classes = set(attributes.get("class", "").split())

        if tag == "a" and "sidebar-link" in classes:
            self.sidebar.append(attributes.get("href", ""))

        if tag == "div" and "section-bar" in classes:
            self.section = attributes.get("data-section", "")
            self.sections.setdefault(self.section, [])
            return

        if tag == "a" and ("tabbar-link" in classes or "section-link" in classes):
            entry = {
                "href": attributes.get("href", ""),
                "label": "",
                "aria_current": attributes.get("aria-current", ""),
                "classes": sorted(classes),
            }
            if "tabbar-link" in classes:
                entry["tab"] = attributes.get("data-tab", "")
                self._open = ("tab", entry)
            else:
                entry["section"] = self.section or ""
                self._open = ("section", entry)

    def handle_data(self, data: str) -> None:
        if self._open is not None and data.strip() and not self._open[1]["label"]:
            self._open[1]["label"] = data.strip()

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._open is not None:
            kind, entry = self._open
            self._open = None
            if kind == "tab":
                self.tabs.append(entry)
            else:
                self.sections.setdefault(entry["section"], []).append(entry)
        elif tag == "div" and self.section is not None:
            self.section = None


def _nav(html: str) -> _NavParser:
    parser = _NavParser()
    parser.feed(html)
    return parser


def _tabbar_html(html: str) -> str:
    """The tab bar's own markup, from ``<nav class="tabbar"`` to its close."""
    match = re.search(r"<nav class=\"tabbar\".*?</nav>", html, re.S)
    assert match is not None, 'no <nav class="tabbar"> in the response'
    return match.group(0)


def _router_pages() -> set[str]:
    """The app's full pages, derived from the router.

    The HTMX fragments (``/dashboard/stats-bar``, ``/explore/chart``,
    ``/history/rows`` …) are partials, not pages, and they live one segment
    deeper — which is how they are told apart here.  Two-segment pages that are
    reached *from* a surface rather than from the bar are deliberately not part
    of the tab information architecture either: ``/demo/components`` (the
    component gallery) and ``/track/<id>`` (C-5's *Open context* page, which a
    history row links to).
    """
    found: set[str] = set()
    for route in pages.router.routes:
        if "GET" not in getattr(route, "methods", set()):
            continue
        response_class = getattr(route, "response_class", None)
        if not isinstance(response_class, type) or not issubclass(
            response_class, HTMLResponse
        ):
            continue
        path = getattr(route, "path", "")
        if len([part for part in path.strip("/").split("/") if part]) <= 1:
            found.add(path)
    return found


def _style_block_after(marker: str) -> str:
    css = STYLE.read_text()
    assert marker in css, f"{marker!r} is missing from {STYLE.name}"
    return css[css.index(marker) :]


@pytest.fixture(scope="module")
def client() -> TestClient:
    """The pages router on a minimal app, with the database reported offline.

    Every page renders its degraded state, which is all this module needs: the
    navigation is the same shell on every page.  ``OSError``-free and
    hermetic — no database, no network, no server.
    """
    app = FastAPI()
    app.state.db_available = False
    app.include_router(pages.router)
    return TestClient(app)


def _get(client: TestClient, path: str) -> str:
    response = client.get(path)
    assert response.status_code == 200, f"GET {path} -> {response.status_code}"
    return response.text


# ---------------------------------------------------------------------------
# The five destinations
# ---------------------------------------------------------------------------


class TestTheBarRenders:
    def test_five_destinations_in_order_as_links(self, client: TestClient) -> None:
        tabs = _nav(_get(client, "/")).tabs
        assert [(t["tab"], t["label"], t["href"]) for t in tabs] == list(TABS)

    def test_each_destination_is_a_plain_link(self, client: TestClient) -> None:
        bar = _tabbar_html(_get(client, "/chat"))
        assert bar.count("<a ") == len(TABS)
        assert "onclick" not in bar
        assert "hx-" not in bar, "the bar must not depend on HTMX"
        assert "<script" not in bar
        for _, _, href in TABS:
            assert f'href="{href}"' in bar

    def test_the_destinations_are_served(self, client: TestClient) -> None:
        for _, _, href in TABS:
            assert client.get(href).status_code == 200

    def test_the_marked_tab_is_the_page_being_rendered(
        self, client: TestClient
    ) -> None:
        for path in sorted(PAGE_SECTION):
            tabs = _nav(_get(client, path)).tabs
            marked = [t for t in tabs if "is-current" in t["classes"]]
            assert len(marked) == 1, f"{path}: {len(marked)} tabs marked -> {marked}"
            assert marked[0]["tab"] == PAGE_SECTION[path], path
            assert marked[0]["aria_current"] == "page", path
            for tab in tabs:
                if tab is not marked[0]:
                    assert not tab["aria_current"], f"{path}: {tab['tab']} also marked"

    def test_an_alias_and_a_second_page_share_a_tab(self, client: TestClient) -> None:
        # /chat is the same chat surface as /; /onboarding is a different page:
        # both are Chat/Home respectively and only / and /dashboard are bar hrefs.
        assert [
            t["tab"] for t in _nav(_get(client, "/chat")).tabs if t["aria_current"]
        ] == ["chat"]
        assert [
            t["tab"]
            for t in _nav(_get(client, "/onboarding")).tabs
            if t["aria_current"]
        ] == ["home"]


# ---------------------------------------------------------------------------
# The information architecture: 15 pages, ≤ 2 taps
# ---------------------------------------------------------------------------


class TestTheMapping:
    def test_every_router_page_has_a_home(self) -> None:
        served = _router_pages()
        # 13 before this wave; 16 from its three new pages — /history (C-5),
        # /digest (G-4) and the library grid's own page (D-1); 17 since E-1
        # added the discovery hub (the five entry screens behind it are
        # two-segment pages, reached from the hub like /track/<id>); 18 with
        # G-6's /jobs; 19 with C-11's /time-machine — the dated view belongs to
        # the Library tab, beside the history it walks back through; 20 with
        # C-12's /year-in-review (the export routes are two-segment downloads,
        # so they are not pages here); 21 with S5's /settings, the system
        # surface the header gear opens.
        assert len(served) == 22, sorted(served)
        assert served == set(PAGE_SECTION), (
            "a page in the router without a tab, or a tab without a page: "
            f"{served ^ set(PAGE_SECTION)}"
        )

    def test_the_section_switcher_lists_the_pages_of_its_tab(
        self, client: TestClient
    ) -> None:
        for path in sorted(PAGE_SECTION):
            nav = _nav(_get(client, path))
            section = PAGE_SECTION[path]
            listed = nav.sections.get(section)
            if len(SECTION_PAGES[section]) == 1:
                # A tab whose landing is the only page inside it needs no
                # switcher: the bar row above is the whole of that section.
                assert listed is None, f"{path}: unexpected switcher for {section}"
                assert nav.tabs, path
                continue
            assert listed is not None, f"{path}: no section switcher for {section}"
            assert [link["href"] for link in listed] == list(SECTION_PAGES[section]), (
                path
            )
            current = [link["href"] for link in listed if link["aria_current"]]
            assert current == [ALIASES.get(path, path)], path

    def test_every_page_is_two_taps_from_every_tab(self, client: TestClient) -> None:
        """The roadmap's acceptance: 14 pages, ≤ 2 taps, measured not asserted.

        Model of the taps, built from the responses: standing on a tab's
        landing you can tap any of the five destinations (one tap, because
        every destination has a URL of its own), then any page its section
        switcher names (two taps).  A tab's own landing is the tab itself.
        """
        switchers: dict[str, set[str]] = {}
        landings: dict[str, str] = {}
        canonical = {path: ALIASES.get(path, path) for path in PAGE_SECTION}
        for path in sorted(PAGE_SECTION):
            nav = _nav(_get(client, path))
            section = PAGE_SECTION[path]
            links = {link["href"] for link in nav.sections.get(section, [])}
            switchers[section] = links
            assert canonical[path] in links or len(SECTION_PAGES[section]) == 1, (
                f"{path}: the {section} switcher does not name the page it is on"
            )
        for tab, _, href in TABS:
            landings[tab] = href

        # One tap from the landing you are standing on reaches every landing.
        assert set(landings.values()) <= set(PAGE_SECTION)

        unreachable: list[tuple[str, str, int | None]] = []
        for tab, landing in landings.items():
            for path in sorted(PAGE_SECTION):
                target = canonical[path]
                if target == landing:
                    taps: int | None = 0
                elif target in switchers.get(tab, set()):
                    taps = 1
                elif target in landings.values() or any(
                    target in links for links in switchers.values()
                ):
                    taps = 2  # tap the tab that owns it, then the page
                else:
                    taps = None
                if taps is None or taps > 2:
                    unreachable.append((tab, path, taps))
        assert not unreachable, unreachable

        # And the pages a tab owns are one tap from it, not two.
        for path, section in PAGE_SECTION.items():
            if canonical[path] != landings[section]:
                assert canonical[path] in switchers[section], path

    def test_the_sidebar_and_the_bar_agree(self, client: TestClient) -> None:
        # Every link the sidebar carries is a page with a tab, so the desktop
        # nav and the phone nav cannot drift apart.
        nav = _nav(_get(client, "/"))
        assert len(nav.sidebar) >= 10, nav.sidebar
        assert set(nav.sidebar) <= set(PAGE_SECTION), set(nav.sidebar) - set(
            PAGE_SECTION
        )

    def test_an_alias_is_never_a_destination_of_its_own(
        self, client: TestClient
    ) -> None:
        nav = _nav(_get(client, "/chat"))
        destinations = [tab["href"] for tab in nav.tabs] + [
            link["href"] for links in nav.sections.values() for link in links
        ]
        assert "/chat" not in destinations
        assert nav.sidebar.count("/chat") <= 1  # the sidebar may keep the alias


# ---------------------------------------------------------------------------
# No JavaScript, tokens, tap floor
# ---------------------------------------------------------------------------


class TestTheBarNeedsNoScript:
    def test_the_marking_is_in_the_markup(self, client: TestClient) -> None:
        # TestClient never executes JavaScript: a marked tab in these responses
        # is a marked tab with scripting off, which is the requirement.
        for path in ("/", "/chat", "/system-status"):
            assert 'aria-current="page"' in _tabbar_html(_get(client, path)), path

    def test_the_source_template_marks_from_the_request_path(self) -> None:
        template = BASE.read_text()
        assert "request.url.path" in template
        assert "tab_sections" in template
        # The five ids exist exactly once as data-tab attributes.
        for tab, _, href in TABS:
            assert template.count(f'data-tab="{tab}"') == 1, tab
            assert template.count(f'data-href="{href}"') == 1, href


class TestTheBarIsTokenOnly:
    def test_the_new_css_states_no_colour_or_spacing_literal(self) -> None:
        block = _style_block_after(B2_CSS_MARKER)
        assert not COLOUR_LITERAL.search(block), COLOUR_LITERAL.findall(block)
        # The one width the block may name is the canonical breakpoint query.
        assert block.count(CANONICAL_QUERY) == 1, block.count(CANONICAL_QUERY)
        without_query = block.replace(
            CANONICAL_QUERY, "@media (max-width: var(--bp-md))"
        )
        assert not SPACING_LITERAL.search(without_query), SPACING_LITERAL.findall(
            without_query
        )

    def test_tap_floor_and_safe_area_are_token_backed(self) -> None:
        block = _style_block_after(B2_CSS_MARKER)
        assert "min-height: var(--tap-comfortable)" in block
        assert "min-width: var(--tap-min)" in block
        assert "env(safe-area-inset-bottom)" in block
        # The phone trades the sidebar for the bar.
        assert re.search(r"\.sidebar\s*\{\s*display:\s*none;", block)
        assert re.search(r"\.tabbar\s*\{\s*display:\s*none;", block)
