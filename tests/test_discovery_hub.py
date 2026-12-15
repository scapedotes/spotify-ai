"""E-1 · the discovery hub (IMG-3 / IMG-4).

The roadmap row's three acceptance criteria are read off the response, not
restated from the constants:

(a) **all five entry points are reachable in one tap** — the hub renders five
    cards, each one a single ``<a>`` with nothing interactive inside it, and
    each card's href answers 200 when it is fetched, so "one tap" is a working
    door and not a dangling link;
(b) **each states what it does in one sentence** — every card carries its own
    summary, and the summary is one sentence (one terminal full stop, nothing
    sentence-like before it);
(c) **the hub renders without any prior selection** — ``GET /discover`` with no
    query string, no seed and the database reported offline returns the whole
    screen; the five rows are a constant, so nothing is picked first.

The five labels are asserted as the roadmap words them, in the images' order,
because settling that IA is the point of the item.  Nothing here touches the
network or the database: the client is a pages-only app, exactly like
``test_tab_nav.py``.
"""

import html
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from spotify_ai.web import pages
from spotify_ai.web.discovery import ENTRY_POINTS, HUB_PATH, HUB_SUBTITLE, HUB_TITLE

#: The five surfaces, as IMG-3/IMG-4 and the roadmap row name them, in the
#: order the screen must render them.
ROADMAP_LABELS: tuple[str, ...] = (
    "Similar songs",
    "Artist discography",
    "Explore genres",
    "Discover unknown",
    "Releases",
)

#: The surfaces whose own item has since landed: ``slug -> item``.
#:
#: E-1 owns the door, and E-2…E-6 own the results.  When one of those items
#: ships, the entry screen stops saying "results are not built yet" — so E-1's
#: assertion has to change with it rather than be deleted.  A delivered surface
#: is asserted the other way round: the placeholder is **gone** and the item's
#: own result list is **there**, which is what stops a later edit from quietly
#: reverting a delivered surface to the placeholder.
DELIVERED: dict[str, str] = {
    "discography": "E-3",
    "similar": "E-2",
    "genres": "E-4",
    "releases": "E-6",
    "unknown": "E-5",
}

#: The attribute a delivered surface's own screen is recognised by — one that is
#: rendered whether or not the database answered, so this stays a statement
#: about the route rather than about the data.
DELIVERED_MARKERS: dict[str, str] = {
    "discography": "data-discography-picker",
    "similar": 'data-testid="similar-seed-picker"',
    "genres": 'data-testid="genres-picker"',
    "releases": 'data-testid="releases-window"',
    "unknown": 'data-testid="unknown-picker"',
}

COMPONENTS_CSS = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "spotify_ai"
    / "web"
    / "static"
    / "css"
    / "components.css"
)


class _CardParser(HTMLParser):
    """Collects the hub's cards as ``(href, text, nested tags)``."""

    INTERACTIVE = ("a", "button", "input", "select", "textarea")

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[tuple[str, str, tuple[str, ...]]] = []
        self._open: int | None = None
        self._href = ""
        self._text: list[str] = []
        self._nested: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key: (value or "") for key, value in attrs}
        classes = set(attributes.get("class", "").split())
        if tag == "a" and "discovery-card" in classes:
            self._open = len(self.cards)
            self._href = attributes.get("href", "")
            self._text = []
            self._nested = []
            return
        if self._open is not None and tag in self.INTERACTIVE:
            self._nested.append(tag)

    def handle_data(self, data: str) -> None:
        if self._open is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._open is not None:
            self.cards.append((self._href, "".join(self._text), tuple(self._nested)))
            self._open = None


def _cards(markup: str) -> list[tuple[str, str, tuple[str, ...]]]:
    parser = _CardParser()
    parser.feed(markup)
    return parser.cards


def _dependency_calls(dependant: object) -> set[object]:
    """Every callable in a route's dependency tree, transitively."""
    found: set[object] = set()
    for dependency in getattr(dependant, "dependencies", []):
        found.add(getattr(dependency, "call", None))
        found |= _dependency_calls(dependency)
    return found


def _plain(html_text: str) -> str:
    """*html_text* with entities resolved — Jinja escapes ``'`` as ``&#39;``."""
    return html.unescape(html_text)


@pytest.fixture(scope="module")
def client() -> TestClient:
    """The pages router only, with the database reported offline.

    No ``get_service`` override: the hub may not resolve a service dependency,
    so a hub that grew a database read would fail here rather than pass.
    """
    app = FastAPI()
    app.state.db_available = False
    app.include_router(pages.router)
    return TestClient(app)


def _get(client: TestClient, path: str) -> str:
    response = client.get(path)
    assert response.status_code == 200, f"GET {path} -> {response.status_code}"
    return response.text


def _sentences(summary: str) -> int:
    """How many sentences *summary* is: full stops that end a clause.

    A terminal full stop is the only one allowed, so an abbreviation or a
    second sentence ("X. Y.") counts as more than one.
    """
    return len(re.findall(r"\.(?:\s|$)", summary))


# ---------------------------------------------------------------------------
# (c) the hub renders without any prior selection
# ---------------------------------------------------------------------------


class TestTheHubNeedsNoSelection:
    def test_the_hub_is_served_with_no_query_string(self, client: TestClient) -> None:
        response = client.get(HUB_PATH)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert "Discover — Spotify AI Analytics" in response.text

    def test_the_hub_renders_with_the_database_offline(
        self, client: TestClient
    ) -> None:
        """No seed, no period, no service: the five rows are a constant."""
        body = _plain(_get(client, HUB_PATH))
        for label in ROADMAP_LABELS:
            assert label in body, label
        assert HUB_SUBTITLE in body
        assert HUB_TITLE in body

    def test_the_hub_depends_on_no_service(self) -> None:
        """The hub resolves no service and adds no dependency of its own.

        A page that needed a seed track, an artist or a period would carry
        ``get_service``; the hub must not.  What it does inherit is the shell's
        one theme lookup, added to the router as a whole by B-7 — the same
        dependency every page carries, and one that degrades to "no stored
        theme" when the database is unreachable.  So the check is that the
        route's own tree adds nothing to what the router already imposes.
        """
        route = next(
            route
            for route in pages.router.routes
            if getattr(route, "path", None) == HUB_PATH
        )
        assert route.include_in_schema is False  # a page, not an API endpoint
        calls = _dependency_calls(route.dependant)
        assert pages.get_service not in calls, "the hub must not build a service"
        inherited = {dep.dependency for dep in pages.router.dependencies}
        # ``_profile_theme`` itself depends on ``get_db``, which is why the
        # router's own tree is compared with get_db set aside.
        assert calls - {pages.get_db} == inherited, calls


# ---------------------------------------------------------------------------
# (a) all five entry points are reachable in one tap
# ---------------------------------------------------------------------------


class TestOneTapToEveryEntryPoint:
    def test_the_hub_renders_exactly_five_cards(self, client: TestClient) -> None:
        cards = _cards(_get(client, HUB_PATH))
        assert len(cards) == len(ROADMAP_LABELS) == len(ENTRY_POINTS)

    def test_the_cards_are_the_roadmap_surfaces_in_order(
        self, client: TestClient
    ) -> None:
        body = _get(client, HUB_PATH)
        cards = _cards(body)
        for card, label in zip(cards, ROADMAP_LABELS, strict=True):
            assert label in card[1], (label, card)
            # The label appears once on the page: no card is restated below.
            assert body.count(label) == 1, label

    def test_each_card_is_a_single_link(self, client: TestClient) -> None:
        """One tap: the card is one anchor and holds nothing interactive."""
        cards = _cards(_get(client, HUB_PATH))
        assert all(card[2] == () for card in cards), cards

    def test_every_card_href_answers(self, client: TestClient) -> None:
        for entry in ENTRY_POINTS:
            response = client.get(entry.href)
            assert response.status_code == 200, entry.href
            assert entry.label in response.text, entry.href

    def test_the_hrefs_are_the_registry_contract(self, client: TestClient) -> None:
        body = _get(client, HUB_PATH)
        hrefs = [card[0] for card in _cards(body)]
        assert hrefs == [entry.href for entry in ENTRY_POINTS]
        for entry in ENTRY_POINTS:
            assert entry.href == f"{HUB_PATH}/{entry.slug}"
            assert body.count(f'href="{entry.href}"') == 1, entry.href

    def test_the_hub_is_one_tap_from_the_bar_and_the_sidebar(
        self, client: TestClient
    ) -> None:
        """The hub itself has a home: Discover lands on it, desktop and phone."""
        body = _get(client, "/")
        assert f'data-tab="discover" data-href="{HUB_PATH}"' in body
        assert re.search(rf'class="tabbar-link[^"]*"\s+href="{HUB_PATH}"', body)
        assert f'href="{HUB_PATH}" class="sidebar-link ' in body

    @settings(max_examples=50)
    @given(
        st.text(
            alphabet=st.characters(min_codepoint=97, max_codepoint=122),
            min_size=1,
            max_size=12,
        )
    )
    def test_the_surface_route_serves_the_five_slugs_and_404s_the_rest(
        self, slug: str
    ) -> None:
        """Any path under /discover is a surface or a 404 — never a blank 200."""
        app = FastAPI()
        app.state.db_available = False
        app.include_router(pages.router)
        response = TestClient(app).get(f"{HUB_PATH}/{slug}")
        # "liked" is the hub's HTMX fragment rail (a surface, not a slug).
        surfaces = {entry.slug for entry in ENTRY_POINTS} | {"liked"}
        if slug in surfaces:
            assert response.status_code == 200, slug
        else:
            assert response.status_code == 404, slug


# ---------------------------------------------------------------------------
# (b) each entry point states what it does in one sentence
# ---------------------------------------------------------------------------


class TestOneSentencePerEntryPoint:
    def test_each_card_carries_its_summary(self, client: TestClient) -> None:
        body = _plain(_get(client, HUB_PATH))
        for entry in ENTRY_POINTS:
            assert entry.summary in body, entry.slug

    def test_the_summary_is_one_sentence(self) -> None:
        for entry in ENTRY_POINTS:
            assert entry.summary.endswith("."), entry.slug
            assert _sentences(entry.summary) == 1, entry.summary
            assert "!" not in entry.summary and "?" not in entry.summary, entry.summary
            assert entry.summary.strip() == entry.summary, entry.slug

    def test_every_surface_screen_carries_the_same_sentence(
        self, client: TestClient
    ) -> None:
        """The card and the screen behind it cannot state different things."""
        for entry in ENTRY_POINTS:
            body = _plain(_get(client, entry.href))
            assert entry.summary in body, entry.slug
            assert entry.item in body, entry.slug


class TestTheEntryScreens:
    def test_an_unknown_surface_is_a_404(self, client: TestClient) -> None:
        assert client.get(f"{HUB_PATH}/not-a-surface").status_code == 404

    def test_an_entry_screen_says_the_item_that_fills_it(
        self, client: TestClient
    ) -> None:
        """E-1 owns the door; the results are E-2…E-6's, and the screen says so.

        Once an item lands (``DELIVERED``), the placeholder is asserted *absent*
        and the surface's own result list *present*: the same test, pointed at
        the delivered state, so neither half can regress silently.
        """
        for entry in ENTRY_POINTS:
            body = _get(client, entry.href)
            assert entry.item in body, entry.slug
            if entry.slug in DELIVERED:
                assert DELIVERED[entry.slug] == entry.item, entry.slug
                assert "Results are not built yet" not in body, entry.slug
                assert DELIVERED_MARKERS[entry.slug] in body, entry.slug
                continue
            assert "Results are not built yet" in body, entry.slug
            # Honest, not a simulation: no result row of any kind.
            assert "ui-track-actions" not in body, entry.slug

    def test_the_surface_e_2_owns_is_no_longer_the_placeholder(
        self, client: TestClient
    ) -> None:
        """The door E-2 fills states the item that filled it, not a promise."""
        body = _get(client, f"{HUB_PATH}/similar")
        assert "Results are not built yet" not in body
        assert 'data-testid="similar-seed-picker"' in body

    def test_the_screens_are_reached_from_the_hub_not_the_bar(
        self, client: TestClient
    ) -> None:
        """Like /track/<id>: a surface has no tab of its own, but keeps the one
        that links to it marked, so the owner is not dropped out of the IA."""
        body = _get(client, f"{HUB_PATH}/similar")
        assert 'class="tabbar-link is-current"' in body


# ---------------------------------------------------------------------------
# Tokens: the card adds no literal, and meets the tap floor
# ---------------------------------------------------------------------------


class TestTheCardMeetsTheTapFloor:
    def test_the_card_uses_the_component_layer_token_floor(self) -> None:
        css = COMPONENTS_CSS.read_text(encoding="utf-8")
        block = css[css.index(".discovery-card {") :]
        block = block[: block.index("}")]
        assert "min-height: var(--tap-comfortable)" in block
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(", block)
        assert not re.search(r"(?<![\w-])\d+(?:\.\d+)?(?:px|rem|em)(?![\w-])", block)
